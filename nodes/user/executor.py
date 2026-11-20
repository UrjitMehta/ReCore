
"""
executor.py

User VM job execution component.

Responsibilities:
    - Launch submitted jobs as operating-system processes.
    - Track active and completed jobs.
    - Capture standard output and standard error.
    - Report process completion and exit status.
    - Support job termination.

This component runs inside each User VM.

Note:
    requested_vcpus is scheduling metadata. Physical or
    virtual CPU allocation is managed separately by the
    Windows host through VirtualBox.
"""

import os
import subprocess
import threading

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from common.models import JobRequest, JobStatus


class ExecutionError(Exception):
    """Raised when a job cannot be started or managed."""


@dataclass
class ExecutionRecord:
    """Execution information for one job."""

    request: JobRequest
    status: JobStatus
    pid: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    return_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    error: str | None = None


class JobExecutor:
    """
    Execute and monitor jobs submitted to a User VM.

    Each job runs as an independent operating-system process.
    """

    def __init__(self, vm_id: str):
        if not vm_id:
            raise ValueError("vm_id cannot be empty")

        self.vm_id = vm_id

        self._records: dict[str, ExecutionRecord] = {}
        self._processes: dict[str, subprocess.Popen] = {}
        self._completion_events: dict[str, threading.Event] = {}

        self._lock = threading.RLock()

    def start_job(self, request: JobRequest, cwd: str | None = None, env: dict[str, str] | None = None) -> ExecutionRecord:
        """
        Start a job as an operating-system process.

        Args:
            request: Submitted job description.
            cwd: Optional working directory inside the VM.
            env: Optional environment variables.

        Returns:
            ExecutionRecord for the started process.

        Raises:
            ExecutionError: If the job cannot be started.
        """

        if not isinstance(request, JobRequest):
            raise TypeError("request must be a JobRequest instance")

        if request.user_vm_id != self.vm_id:
            raise ExecutionError(
                f"Job {request.job_id} belongs to "
                f"{request.user_vm_id}, not {self.vm_id}"
            )

        with self._lock:
            if request.job_id in self._records:
                raise ExecutionError(f"Job already exists: {request.job_id}")

            started_at = datetime.now(timezone.utc).isoformat()

            process_env = None

            if env is not None:
                process_env = os.environ.copy()
                process_env.update(env)

            try:
                process_options: dict[str, Any] = {
                    "shell": True,
                    "cwd": cwd,
                    "env": process_env,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                }

                if os.name == "nt":
                    process_options["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP)
                else:
                    process_options["start_new_session"] = True

                process = subprocess.Popen(request.command, **process_options)

            except (OSError, ValueError) as exc:
                raise ExecutionError(f"Could not start job {request.job_id}: {exc}") from exc

            record = ExecutionRecord(request=request, status=JobStatus.RUNNING, pid=process.pid, started_at=started_at)

            completion_event = threading.Event()

            self._records[request.job_id] = record
            self._processes[request.job_id] = process
            self._completion_events[request.job_id] = completion_event

            monitor = threading.Thread(target=self._monitor_process, args=(request.job_id, process), name=f"JobMonitor-{request.job_id}", daemon=True)

            monitor.start()

            return record

    def _monitor_process(self, job_id: str, process: subprocess.Popen) -> None:
        """Collect process output and update its final status."""

        try:
            stdout, stderr = process.communicate()

            with self._lock:
                record = self._records[job_id]

                record.stdout = stdout or ""
                record.stderr = stderr or ""
                record.return_code = process.returncode

                record.status = (
                    JobStatus.COMPLETED
                    if process.returncode == 0
                    else JobStatus.FAILED
                )

        except Exception as exc:
            with self._lock:
                record = self._records[job_id]
                record.status = JobStatus.FAILED
                record.error = str(exc)

        finally:
            with self._lock:
                record = self._records[job_id]

                record.finished_at = datetime.now(timezone.utc).isoformat()

                self._processes.pop(job_id, None)

                self._completion_events[job_id].set()

    def get_job(self, job_id: str) -> ExecutionRecord:
        """Retrieve the execution record for a job."""

        with self._lock:
            if job_id not in self._records:
                raise KeyError(f"Unknown job ID: {job_id}")

            return self._records[job_id]

    def get_running_jobs(self) -> list[str]:
        """Return IDs of jobs currently executing."""

        with self._lock:
            return [
                job_id
                for job_id, record in self._records.items()
                if record.status == JobStatus.RUNNING
            ]

    def wait_for_job(self, job_id: str, timeout: float | None = None) -> ExecutionRecord:
        """
        Wait for a job to finish.

        Args:
            job_id: Job to monitor.
            timeout: Maximum wait time in seconds.
                      None means wait indefinitely.

        Raises:
            TimeoutError: If the job does not finish in time.
        """

        with self._lock:
            if job_id not in self._records:
                raise KeyError(f"Unknown job ID: {job_id}")

            completion_event = self._completion_events[job_id]

        if not completion_event.wait(timeout):
            raise TimeoutError(f"Timed out waiting for job {job_id}")

        return self.get_job(job_id)

    def terminate_job(self, job_id: str, timeout: float = 5.0) -> ExecutionRecord:
        """Terminate a running job."""

        with self._lock:
            if job_id not in self._records:
                raise KeyError(f"Unknown job ID: {job_id}")

            record = self._records[job_id]
            process = self._processes.get(job_id)

            if record.status != JobStatus.RUNNING or process is None:
                raise ExecutionError(f"Job {job_id} is not running")

            process.terminate()

        try:
            return self.wait_for_job(job_id, timeout=timeout)

        except TimeoutError:
            process.kill()
            return self.wait_for_job(job_id)

    def get_all_jobs(self) -> list[ExecutionRecord]:
        """Return all execution records."""

        with self._lock:
            return list(self._records.values())
