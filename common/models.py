
"""
Shared data models for the ReCore resource management system.

These models define the information exchanged between:
    - Windows Server (central scheduler)
    - Root VM (resource coordinator)
    - User VMs (job submitters and executors)
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class JobStatus(str, Enum):
    """Possible states of a submitted job."""

    SUBMITTED = "submitted"
    QUEUED = "queued"
    ALLOCATED = "allocated"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"


@dataclass
class JobRequest:
    """A job submitted by a User VM to the Windows Server."""

    job_id: str
    user_vm_id: str
    command: str
    requested_vcpus: int
    priority: int = 0
    estimated_runtime_seconds: float | None = None
    submitted_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.job_id:
            raise ValueError("job_id cannot be empty")

        if not self.user_vm_id:
            raise ValueError("user_vm_id cannot be empty")

        if not self.command.strip():
            raise ValueError("command cannot be empty")

        if self.requested_vcpus < 1:
            raise ValueError("requested_vcpus must be at least 1")


@dataclass
class VMResourceReport:
    """Resource usage report sent by a User VM to the Root VM."""

    vm_id: str
    total_vcpus: int
    available_vcpus: int
    cpu_usage_percent: float
    running_jobs: int
    reported_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def __post_init__(self):
        if self.total_vcpus < 1:
            raise ValueError("total_vcpus must be at least 1")

        if not 0 <= self.available_vcpus <= self.total_vcpus:
            raise ValueError("available_vcpus must be between 0 and total_vcpus")

        if not 0 <= self.cpu_usage_percent <= 100:
            raise ValueError("cpu_usage_percent must be between 0 and 100")

        if self.running_jobs < 0:
            raise ValueError("running_jobs cannot be negative")


@dataclass
class ResourceAllocation:
    """Records the resources assigned to a job."""

    job_id: str
    user_vm_id: str
    allocated_vcpus: int
    allocated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    status: JobStatus = JobStatus.ALLOCATED

    def __post_init__(self):
        if self.allocated_vcpus < 1:
            raise ValueError("allocated_vcpus must be at least 1")


@dataclass
class RootResourceSnapshot:
    """Consolidated resource information maintained by the Root VM."""

    root_vm_id: str
    user_vm_reports: list[VMResourceReport] = field(default_factory=list)
    reserve_pool_vcpus: int = 0
    reported_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def __post_init__(self):
        if self.reserve_pool_vcpus < 0:
            raise ValueError("reserve_pool_vcpus cannot be negative")