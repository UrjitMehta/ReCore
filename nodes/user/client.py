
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
        self.transport = HTTPTransport()

        self._lock = threading.RLock()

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

    def request_allocation(self) -> dict[str, Any]:
        """Request the next available allocation for this VM."""

        return self._send(endpoint_key="allocation", message_type=MessageType.RESOURCE_ALLOCATION_REQUEST, payload={ "vm_id": self.vm_id})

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

        record = self.executor.start_job(request)

        self.report_job_status(request.job_id, status="running", pid=record.pid)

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

    def report_resources(self) -> dict[str, Any]:
        """
        Report current VM resource information.

        CPU availability is based on the VM's currently
        configured logical processors and observed CPU use.
        """

        total_vcpus = psutil.cpu_count(logical=True) or 1

        cpu_usage = psutil.cpu_percent(interval=0.2)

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
