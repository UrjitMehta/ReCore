
"""
client.py

User VM client for the ReCore resource management system.

Responsibilities:
    - Communicate with the central Windows Server.
    - Submit jobs for scheduling.
    - Request job allocations.
    - Execute allocated jobs using JobExecutor.
    - Report job completion and failure.
    - Report VM resource usage.
    - Send heartbeats.

This module runs inside each actual VirtualBox User VM.
"""

import os
import platform
import threading
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

import psutil
import time

from common.models import JobRequest, VMResourceReport
from common.protocol import Message, MessageType
from common.transport import HTTPTransport
from nodes.user.executor import JobExecutor


class UserVMClientError(Exception):
    """Raised when a User VM client operation fails."""


class UserVMClient:
    """HTTP client connecting one User VM to the ReCore server."""

    def __init__(self, vm_id: str, root_url: str, timeout: float = 10.0):
        if not vm_id:
            raise ValueError("vm_id cannot be empty")

        if not root_url:
            raise ValueError("root_url cannot be empty")

        self.vm_id = vm_id
        self.root_url = root_url.rstrip("/")
        self.timeout = timeout

        self.executor = JobExecutor(vm_id=vm_id)
        self.transport = HTTPTransport(timeout=timeout)

        self._lock = threading.RLock()

        # CPU time per process at the previous resource report.
        self._cpu_sample: tuple[float, float, dict] | None = None

        # These paths form the client/server HTTP contract.
        # They will be implemented in server/main.py.
        self.endpoints = {
            "submit": "/jobs/submit",
            "allocation": "/jobs/allocation",
            "status": "/jobs/status",
            "resources": "/resources/report",
            "heartbeat": "/heartbeat",
        }

    def _send(self, endpoint_key: str, message_type: MessageType, payload: dict[str, Any]) -> dict[str, Any]:
        """Send a protocol message to the Root VM."""

        if endpoint_key not in self.endpoints:
            raise ValueError(f"Unknown endpoint: {endpoint_key}")

        message = Message(message_type=message_type, sender=self.vm_id, receiver="ROOT", payload=payload)

        endpoint = self.root_url + self.endpoints[endpoint_key]

        try:
            return self.transport.send(endpoint, message)

        except Exception as exc:
            raise UserVMClientError(f"Communication failed for {endpoint}: {exc}") from exc

    def submit_job(self, request: JobRequest) -> dict[str, Any]:
        """Submit a job to the central scheduler."""

        if request.user_vm_id != self.vm_id:
            raise UserVMClientError("Cannot submit a job belonging to another VM")

        return self._send(endpoint_key="submit", message_type=MessageType.JOB_SUBMISSION, payload={ "job": asdict(request)})

    def get_online_cpu_ids(self) -> list[int]:
        """Read the CPU IDs currently online inside this Linux VM."""

        online_path = "/sys/devices/system/cpu/online"

        try:
            with open(online_path, "r", encoding="utf-8") as file:
                cpu_ranges = file.read().strip()

            online_ids = set()

            for item in cpu_ranges.split(","):
                if "-" in item:
                    start, end = map(int, item.split("-", 1))
                    online_ids.update(range(start, end + 1))
                else:
                    online_ids.add(int(item))

            if not online_ids or 0 not in online_ids:
                raise ValueError("CPU 0 must be online")

            return sorted(online_ids)

        except (OSError, ValueError) as exc:
            raise UserVMClientError(
                f"Could not read online CPU IDs: {exc}"
            ) from exc


    def wait_for_online_vcpus(
        self,
        expected_count: int,
        timeout: float = 20.0,
        interval: float = 0.25,
    ) -> list[int]:
        """Wait until the guest reports the expected online CPU count."""

        if expected_count < 1:
            raise ValueError("expected_count must be at least 1")

        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            online_cpu_ids = self.get_online_cpu_ids()

            if len(online_cpu_ids) == expected_count and 0 in online_cpu_ids:
                return online_cpu_ids

            time.sleep(interval)

        actual_cpu_ids = self.get_online_cpu_ids()

        raise UserVMClientError(
            f"Expected {expected_count} online vCPUs, "
            f"but {self.vm_id} reports {len(actual_cpu_ids)}: "
            f"{actual_cpu_ids}"
        )


    def request_allocation(self) -> dict[str, Any]:
        """Request the next available allocation for this VM."""

        return self._send(
            endpoint_key="allocation",
            message_type=MessageType.RESOURCE_ALLOCATION_REQUEST,
            payload={
                "vm_id": self.vm_id,
                "online_cpu_ids": self.get_online_cpu_ids(),
            },
        )

    def execute_allocation(self, allocation: dict[str, Any]) -> dict[str, Any]:
        """
        Execute a job authorized by the central scheduler.

        Expected allocation payload:
            {
                "job": {
                    "job_id": "...",
                    "user_vm_id": "...",
                    "command": "...",
                    "requested_vcpus": 2
                }
            }
        """

        job_data = allocation.get("job")

        if not isinstance(job_data, dict):
            raise UserVMClientError("Allocation response does not contain a valid job")

        try:
            request = JobRequest(**job_data)
        except (TypeError, ValueError) as exc:
            raise UserVMClientError(f"Invalid allocated job: {exc}") from exc

        if request.user_vm_id != self.vm_id:
            raise UserVMClientError("Server allocated a job to the wrong VM")

        expected_vcpus = allocation.get("expected_online_vcpus")

        if (
            not isinstance(expected_vcpus, int)
            or isinstance(expected_vcpus, bool)
            or expected_vcpus < 1
        ):
            raise UserVMClientError(
                "Allocation does not contain a valid expected_online_vcpus value"
            )

        online_cpu_ids = self.wait_for_online_vcpus(expected_vcpus)

        record = self.executor.start_job(request)

        self.report_job_status(
            request.job_id,
            status="running",
            pid=record.pid,
            online_cpu_ids=online_cpu_ids,
        )

        return {"job_id": request.job_id, "status": record.status.value, "pid": record.pid}

    def report_job_status(self, job_id: str, status: str, **details: Any) -> dict[str, Any]:
        """Report a job status update to the server."""

        return self._send(
            endpoint_key="status",
            message_type=MessageType.JOB_STATUS_REQUEST,
            payload={"job_id": job_id, "vm_id": self.vm_id, "status": status, "details": details}
        )

    def report_finished_job(self, job_id: str) -> dict[str, Any]:
        """Report the final result of a completed or failed job."""

        record = self.executor.get_job(job_id)

        if record.status.value == "completed":
            message_type = MessageType.JOB_COMPLETED
        elif record.status.value == "failed":
            message_type = MessageType.JOB_FAILED
        else:
            raise UserVMClientError(f"Job {job_id} has not finished")

        return self._send(
            endpoint_key="status",
            message_type=message_type,
            payload={
                "job_id": job_id,
                "vm_id": self.vm_id,
                "status": record.status.value,
                "pid": record.pid,
                "return_code": record.return_code,
                "stdout": record.stdout,
                "stderr": record.stderr,
                "error": record.error,
                "finished_at": record.finished_at,
            }
        )

    @staticmethod
    def _process_times() -> tuple[float, float, dict]:
        """(monotonic time, wall-clock time, {(pid, start): CPU seconds})"""

        times = {}

        for process in psutil.process_iter():
            # PID 0 is the Windows idle process: its time is not use.
            if process.pid == 0:
                continue

            try:
                used = process.cpu_times()
                times[(process.pid, process.create_time())] = used.user + used.system
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        return time.monotonic(), time.time(), times

    def busy_cores(self) -> float:
        """
        Cores kept busy since the previous call, from process CPU time.

        The system-wide percentage (psutil.cpu_percent) is sampled at
        timer ticks, and in these VMs it showed 0.28 cores while a job
        really used 1.57. Per-process CPU time is measured precisely.
        """

        if self._cpu_sample is None:
            self._cpu_sample = self._process_times()
            time.sleep(0.5)

        then, wall_then, before = self._cpu_sample
        now, _, after = self._cpu_sample = self._process_times()

        used = 0.0

        for key, seconds in after.items():
            if key in before:
                used += seconds - before[key]
            elif key[1] >= wall_then:
                # Started since the previous sample.
                used += seconds

        return max(0.0, used) / max(now - then, 0.05)

    def report_resources(self) -> dict[str, Any]:
        """
        Report current VM resource information.

        CPU availability is based on the VM's currently
        configured logical processors and observed CPU use.
        """

        total_vcpus = psutil.cpu_count(logical=True) or 1

        cpu_usage = min(100.0, 100.0 * self.busy_cores() / total_vcpus)

        running_jobs = len(self.executor.get_running_jobs())

        # This is a monitoring estimate, not a scheduler
        # allocation ledger. The server maintains allocations.
        available_vcpus = max(0, total_vcpus - running_jobs)

        report = VMResourceReport(vm_id=self.vm_id, total_vcpus=total_vcpus, available_vcpus=available_vcpus, cpu_usage_percent=cpu_usage, running_jobs=running_jobs)

        return self._send(
            endpoint_key="resources",
            message_type=MessageType.RESOURCE_REPORT,
            payload={"report": asdict(report)}
        )

    def send_heartbeat(self) -> dict[str, Any]:
        """Notify the server that this User VM is online."""

        return self._send(
            endpoint_key="heartbeat",
            message_type=MessageType.HEARTBEAT,
            payload={"vm_id": self.vm_id, "hostname": platform.node(), "platform": platform.platform(), "timestamp": datetime.now(timezone.utc).isoformat()}
        )

    def close(self) -> None:
        """Close the HTTP transport."""

        self.transport.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
