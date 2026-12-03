
"""
job_manager.py

Central job lifecycle manager for ReCore.

Responsibilities:
    - Accept job submissions from User VMs.
    - Maintain the pending job queue.
    - Delegate scheduling to FIFO or ReCore.
    - Track job allocation and execution status.
    - Release scheduler-managed resources on completion or failure.

Resource allocation decisions remain the responsibility of
the selected scheduler and ResourceManager.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from common.models import JobRequest, JobStatus
from server.scheduler.base import BaseScheduler


@dataclass
class JobRecord:
    """Internal record maintained for each submitted job."""

    request: JobRequest
    status: JobStatus = JobStatus.QUEUED
    # Server clock, so waiting times do not depend on VM clocks.
    queued_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    allocated_at: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = None
    allocation: dict[str, Any] = field(default_factory=dict)

    @property
    def job_id(self) -> str:
        return self.request.job_id

    @property
    def user_vm_id(self) -> str:
        return self.request.user_vm_id


class JobManager:
    """Manage job submissions, scheduling, and lifecycle transitions."""

    def __init__(self, scheduler: BaseScheduler):
        if scheduler is None:
            raise ValueError("A scheduler instance is required")

        self.scheduler = scheduler

        # Dictionary insertion order preserves submission order.
        self._jobs: dict[str, JobRecord] = {}

        self._lock = RLock()

    def submit_job(self, request: JobRequest) -> JobRecord:
        """
        Register a new job and place it in the pending queue.

        Duplicate job IDs are rejected.
        """

        if not isinstance(request, JobRequest):
            raise TypeError("request must be a JobRequest instance")

        with self._lock:
            if request.job_id in self._jobs:
                raise ValueError(f"Job already exists: {request.job_id}")

            record = JobRecord(request=request)
            self._jobs[request.job_id] = record

            return record

    def schedule_pending(self, resource_state: Any = None) -> list[JobRecord]:
        """
        Ask the selected scheduler to allocate pending jobs.

        FIFO preserves submission order.
        ReCore returns only jobs for which complete resources
        have been secured.

        Successfully scheduled jobs transition to ALLOCATED.
        """

        with self._lock:
            pending_jobs = [
                record
                for record in self._jobs.values()
                if record.status == JobStatus.QUEUED
            ]

            if not pending_jobs:
                return []

            scheduled_jobs = self.scheduler.schedule(pending_jobs, resource_state)

            pending_by_id = {
                record.job_id: record
                for record in pending_jobs
            }

            allocated_records = []

            for scheduled in scheduled_jobs:
                job_id = getattr(scheduled, "job_id", None)

                if job_id not in pending_by_id:
                    raise RuntimeError(
                        f"Scheduler returned an unknown or "
                        f"non-pending job: {job_id}"
                    )

                record = pending_by_id[job_id]

                record.status = JobStatus.ALLOCATED

                if hasattr(self.scheduler, "get_job_allocation"):
                    try:
                        record.allocation = (self.scheduler.get_job_allocation(job_id))

                    except KeyError:
                        # FIFO does not maintain resource allocations.
                        record.allocation = {}

                from datetime import datetime, timezone

                record.allocated_at = datetime.now(timezone.utc).isoformat()

                allocated_records.append(record)

            return allocated_records

    def mark_running(self, job_id: str) -> JobRecord:
        """Transition an allocated job to RUNNING."""

        with self._lock:
            record = self._get_record(job_id)

            if record.status != JobStatus.ALLOCATED:
                raise ValueError(
                    f"Cannot start job {job_id}: "
                    f"current status is {record.status.value}"
                )

            from datetime import datetime, timezone

            record.status = JobStatus.RUNNING
            record.started_at = datetime.now(timezone.utc).isoformat()

            return record

    def complete_job(self, job_id: str) -> JobRecord:
        """Mark a running job as completed and release its resources."""

        with self._lock:
            record = self._get_record(job_id)

            if record.status != JobStatus.RUNNING:
                raise ValueError(
                    f"Cannot complete job {job_id}: "
                    f"current status is {record.status.value}"
                )

            self._release_resources(job_id)

            from datetime import datetime, timezone

            record.status = JobStatus.COMPLETED
            record.completed_at = datetime.now(timezone.utc).isoformat()

            return record

    def fail_job(self, job_id: str, error: str) -> JobRecord:
        """
        Mark an allocated or running job as failed.

        Any scheduler-managed resources are released.
        """

        with self._lock:
            record = self._get_record(job_id)

            if record.status not in (JobStatus.ALLOCATED, JobStatus.RUNNING):
                raise ValueError(
                    f"Cannot fail job {job_id}: "
                    f"current status is {record.status.value}"
                )

            self._release_resources(job_id)

            from datetime import datetime, timezone

            record.status = JobStatus.FAILED
            record.error = str(error)
            record.completed_at = datetime.now(timezone.utc).isoformat()

            return record

    def get_job(self, job_id: str) -> JobRecord:
        """Retrieve a job by its ID."""

        with self._lock:
            return self._get_record(job_id)

    def get_pending_jobs(self) -> list[JobRecord]:
        """Return jobs currently waiting for scheduling."""

        with self._lock:
            return [
                record
                for record in self._jobs.values()
                if record.status == JobStatus.QUEUED
            ]

    def get_jobs(self) -> list[JobRecord]:
        """Return all jobs in submission order."""

        with self._lock:
            return list(self._jobs.values())

    def get_jobs_by_status(self, status: JobStatus) -> list[JobRecord]:
        """Return all jobs matching a particular status."""

        with self._lock:
            return [
                record
                for record in self._jobs.values()
                if record.status == status
            ]

    def _release_resources(self, job_id: str) -> None:
        """
        Release resources through the selected scheduler.

        FIFO has no resource-release operation.
        ReCore releases its direct allocations and lending
        relationships through release_job().
        """

        release_method = getattr(self.scheduler, "release_job", None)

        if callable(release_method):
            release_method(job_id)

    def _get_record(self, job_id: str) -> JobRecord:
        """Retrieve a job record or raise KeyError."""

        if job_id not in self._jobs:
            raise KeyError(f"Unknown job ID: {job_id}")

        return self._jobs[job_id]
