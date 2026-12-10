
"""
resource_manager.py

Central resource accounting for ReCore.

Responsibilities:
    - Register user VMs and their baseline CPU allocations.
    - Track current CPU usage.
    - Track direct host allocations.
    - Calculate underutilized, lendable capacity.
    - Coordinate reserve-backed recursive lending.
    - Restore resources when loans are returned.

The Windows Server owns this manager and the reserve pool.
The Root VM supplies resource information and coordinates
resource monitoring.

Reserve-backed replacement cores:
    - Can be used by the original lending VM.
    - Cannot be lent onward.
    - Are returned to the reserve pool when the original
      lending relationship is released.
"""

import time
from dataclasses import dataclass

from server.resources.reserve_pool import ReservePool
from server.resources.lending_manager import (LendingManager, LendingError)


class ResourceManagerError(Exception):
    """Base exception for resource-management operations."""


class VMNotFoundError(ResourceManagerError):
    """Raised when a VM is not registered."""


class InsufficientVMResourcesError(ResourceManagerError):
    """Raised when a VM cannot safely lend the requested cores."""


class InsufficientHostResourcesError(ResourceManagerError):
    """Raised when the host lacks unallocated CPU capacity."""


@dataclass
class VMResourceState:
    """Resource accounting state for one user VM."""

    vm_id: str

    baseline_cores: int = 0
    direct_cores: int = 0

    borrowed_cores: int = 0
    lent_cores: int = 0

    reserve_replacement_cores: int = 0

    # Capacity committed to scheduled jobs.
    reserved_job_cores: int = 0

    # Actual CPU usage reported by the VM.
    used_cores: int = 0

    # Cores the VM's running jobs are measured to keep busy.
    # None until measured; the full reservation then counts as busy.
    busy_cores: int | None = None

    @property
    def total_capacity(self) -> int:
        """Total capacity currently controlled by this VM."""

        return (self.baseline_cores + self.direct_cores + self.borrowed_cores + self.reserve_replacement_cores - self.lent_cores)

    @property
    def available_for_jobs(self) -> int:
        """
        Capacity available for this VM's own jobs.

        Reported usage is deliberately ignored here: it only
        limits what the VM may lend.
        """

        return max(0, self.total_capacity - self.reserved_job_cores)


    @property
    def lendable_cores(self) -> int:
        """
        Capacity available for lending.

        Reserve-backed replacement cores remain excluded.

        A running job that needs fewer cores than it reserved may
        lend the idle ones. Only the VM's own cores can be lent this
        way, because each is then replaced from the reserve pool.
        """

        if self.busy_cores is not None and self.reserved_job_cores:
            idle = self.total_capacity - self.busy_cores - self.reserve_replacement_cores
            own_unlent = self.baseline_cores + self.direct_cores - self.lent_cores

            return max(0, min(idle, own_unlent))

        occupied_cores = max(self.used_cores, self.reserved_job_cores)

        lendable_capacity = (
            self.baseline_cores
            + self.direct_cores
            + self.borrowed_cores
            - self.lent_cores
            - occupied_cores
        )

        return max(0, lendable_capacity)


class ResourceManager:
    """
    Central host and VM resource-accounting manager.

    The reserve pool is carved out of the physical host's
    total CPU capacity. It is not additional host capacity.

    Example:
        host_total_cores = 20
        reserve_pool_cores = 5
        baseline VM allocations = 10

        Initially unallocated host capacity = 5
    """

    def __init__(self, host_total_cores: int, reserve_pool_cores: int, heartbeat_timeout: float | None = None,
                 spike_buffer: int | None = None, max_vm_cores: int | None = None):

        # A VM cannot run more cores than its configured maximum vCPUs.
        self.max_vm_cores = max_vm_cores

        # Optional reuse of idle cores. Cores that running jobs reserved but
        # are measured not to use may be allocated again, keeping this
        # many back for sudden spikes. None (default) disables it.
        self.spike_buffer = spike_buffer

        # Seconds a VM may be silent and still lend. None disables the check.
        self.heartbeat_timeout = heartbeat_timeout
        self._last_heartbeat: dict[str, float] = {}

        if not isinstance(host_total_cores, int) or isinstance(host_total_cores, bool):
            raise TypeError("host_total_cores must be an integer")

        if not isinstance(reserve_pool_cores, int) or isinstance(reserve_pool_cores, bool):
            raise TypeError("reserve_pool_cores must be an integer")

        if host_total_cores <= 0:
            raise ValueError("host_total_cores must be positive")

        if reserve_pool_cores < 0:
            raise ValueError("reserve_pool_cores cannot be negative")

        if reserve_pool_cores > host_total_cores:
            raise ValueError("Reserve pool cannot exceed host CPU capacity")

        self.host_total_cores = host_total_cores

        self.reserve_pool = ReservePool(total_cores=reserve_pool_cores)

        self.lending_manager = LendingManager(reserve_pool=self.reserve_pool)

        self._vms: dict[str, VMResourceState] = {}

        # Direct host capacity assigned to VMs.
        self._direct_allocations: dict[str, int] = {}

    def register_vm(self, vm_id: str, baseline_cores: int) -> VMResourceState:
        """Register a VM with its baseline CPU allocation."""

        if not vm_id:
            raise ValueError("vm_id cannot be empty")

        if not isinstance(baseline_cores, int) or isinstance(baseline_cores, bool):
            raise TypeError("baseline_cores must be an integer")

        if baseline_cores < 0:
            raise ValueError("baseline_cores cannot be negative")

        if vm_id in self._vms:
            raise ResourceManagerError(f"VM already registered: {vm_id}")

        committed_baseline = sum(vm.baseline_cores for vm in self._vms.values())

        committed_direct = sum(self._direct_allocations.values())

        available = (self.host_total_cores - self.reserve_pool.total_cores - committed_baseline - committed_direct)

        if baseline_cores > available:
            raise InsufficientHostResourcesError(
                f"Cannot register {vm_id} with {baseline_cores} cores. "
                f"Only {available} host cores are uncommitted."
            )

        state = VMResourceState(vm_id=vm_id, baseline_cores=baseline_cores)

        self._vms[vm_id] = state

        return state

    def record_heartbeat(self, vm_id: str) -> bool:
        """Record a heartbeat. Return True if the VM has just come online."""

        self._get_vm(vm_id)

        was_online = self.is_online(vm_id)
        self._last_heartbeat[vm_id] = time.monotonic()

        return not was_online

    def is_online(self, vm_id: str) -> bool:
        """Whether a VM has been heard from recently enough to lend."""

        if self.heartbeat_timeout is None:
            return True

        last_seen = self._last_heartbeat.get(vm_id)

        return last_seen is not None and time.monotonic() - last_seen <= self.heartbeat_timeout

    def update_usage(self, vm_id: str, used_cores: int) -> VMResourceState:
        """
        Update actual CPU-core usage reported for a VM.

        The reported usage must not exceed the VM's
        currently controlled capacity.
        """

        state = self._get_vm(vm_id)

        if not isinstance(used_cores, int) or isinstance(used_cores, bool):
            raise TypeError("used_cores must be an integer")

        if used_cores < 0:
            raise ValueError("used_cores cannot be negative")

        if used_cores > state.total_capacity:
            raise ResourceManagerError(
                f"{vm_id} reports {used_cores} used cores, "
                f"but its capacity is {state.total_capacity}."
            )

        state.used_cores = used_cores

        return state

    def reserve_job_cores(self, vm_id: str, cores: int) -> VMResourceState:
        """Reserve VM capacity for a scheduled job."""

        state = self._get_vm(vm_id)
        self._validate_core_count(cores)

        if cores > state.available_for_jobs:
            raise InsufficientVMResourcesError(
                f"{vm_id} has only {state.available_for_jobs} "
                f"cores available for job reservations."
            )

        state.reserved_job_cores += cores
        state.busy_cores = None

        return state


    def release_job_cores(self, vm_id: str, cores: int) -> VMResourceState:
        """Release capacity previously reserved for scheduled jobs."""

        state = self._get_vm(vm_id)
        self._validate_core_count(cores)

        if cores > state.reserved_job_cores:
            raise ResourceManagerError(
                f"{vm_id} has only {state.reserved_job_cores} "
                f"reserved job cores."
            )

        state.reserved_job_cores -= cores
        state.busy_cores = None

        return state

    def allocate_direct(self, vm_id: str, cores: int) -> VMResourceState:
        """
        Allocate previously unallocated host cores directly
        to a VM.

        Direct allocations are distinct from reserve-pool
        replacement allocations.
        """

        state = self._get_vm(vm_id)

        self._validate_core_count(cores)

        if cores > self.available_host_cores:
            raise InsufficientHostResourcesError(
                f"Requested {cores} direct cores, "
                f"but only {self.available_host_cores} are available."
            )

        state.direct_cores += cores

        self._direct_allocations[vm_id] = (self._direct_allocations.get(vm_id, 0) + cores)

        return state

    def release_direct(self, vm_id: str, cores: int) -> VMResourceState:
        """Return directly allocated host cores to the host."""

        state = self._get_vm(vm_id)

        self._validate_core_count(cores)

        allocated = self._direct_allocations.get(vm_id, 0)

        if cores > allocated:
            raise ResourceManagerError(f"{vm_id} only has {allocated} direct cores allocated.")

        occupied_cores = max(state.used_cores, state.reserved_job_cores)

        if occupied_cores > state.total_capacity - cores:
            raise ResourceManagerError("Cannot release cores committed to job execution.")

        state.direct_cores -= cores

        remaining = allocated - cores

        if remaining:
            self._direct_allocations[vm_id] = remaining
        else:
            self._direct_allocations.pop(vm_id, None)

        return state

    def create_lending(self, loan_id: str, lender_vm_id: str, borrower_vm_id: str, cores: int, parent_loan_id: str | None = None):
        """
        Create a resource-lending relationship.

        Root loan:
            The original lender receives replacement cores
            from the reserve pool.

        Child loan:
            The borrower may lend its received capacity onward.
            No additional reserve capacity is allocated.

        Reserve-backed replacement cores are excluded from
        lendable_cores, so they cannot be lent onward.
        """

        lender = self._get_vm(lender_vm_id)
        borrower = self._get_vm(borrower_vm_id)

        self._validate_core_count(cores)

        if lender_vm_id == borrower_vm_id:
            raise ResourceManagerError("A VM cannot lend resources to itself.")

        if cores > lender.lendable_cores:
            raise InsufficientVMResourcesError(
                f"{lender_vm_id} can lend only "
                f"{lender.lendable_cores} cores, not {cores}."
            )

        # LendingManager reserves replacement capacity for
        # root loans and validates child-loan dependencies.
        loan = self.lending_manager.create_loan(loan_id=loan_id, lender_vm_id=lender_vm_id, borrower_vm_id=borrower_vm_id, cores=cores, parent_loan_id=parent_loan_id)

        # Update accounting only after loan creation succeeds.
        lender.lent_cores += cores
        borrower.borrowed_cores += cores

        if parent_loan_id is None:
            lender.reserve_replacement_cores += cores

        return loan

    def return_lending(self, loan_id: str) -> int:
        """
        Return a lending relationship.

        Child loans must be returned before their parent loan.
        """

        loan = self.lending_manager.get_loan(loan_id)

        if not loan.active:
            raise LendingError(f"Loan is already inactive: {loan_id}")

        lender = self._get_vm(loan.lender_vm_id)
        borrower = self._get_vm(loan.borrower_vm_id)

        # LendingManager checks downstream dependencies and
        # releases reserve capacity for root loans.
        released_cores = self.lending_manager.return_loan(loan_id)

        lender.lent_cores -= released_cores
        borrower.borrowed_cores -= released_cores

        if loan.parent_loan_id is None:
            lender.reserve_replacement_cores -= released_cores

        return released_cores

    @property
    def available_host_cores(self) -> int:
        """
        Host cores not assigned to baseline VMs, direct VM
        allocations, or the reserve pool.
        """

        baseline = sum(vm.baseline_cores for vm in self._vms.values())

        direct = sum(self._direct_allocations.values())

        return (self.host_total_cores - baseline - direct - self.reserve_pool.total_cores + self.reclaimable_cores)

    @property
    def reclaimable_cores(self) -> int:
        """Measured-idle cores that may be allocated a second time."""

        if self.spike_buffer is None:
            return 0

        idle = sum(
            max(0, vm.reserved_job_cores - vm.busy_cores)
            for vm in self._vms.values()
            if vm.busy_cores is not None
        )

        return max(0, idle - self.spike_buffer)

    def get_vm_state(self, vm_id: str) -> VMResourceState:
        """Return the resource state of a registered VM."""

        return self._get_vm(vm_id)

    def snapshot(self) -> dict:
        """Return a complete resource-accounting snapshot."""

        return {
            "host_total_cores": self.host_total_cores,
            "available_host_cores": self.available_host_cores,
            "reclaimable_cores": self.reclaimable_cores,
            "reserve_pool": self.reserve_pool.snapshot(),
            "vms": {
                vm_id: {
                    "online": self.is_online(vm_id),
                    "baseline_cores": vm.baseline_cores,
                    "direct_cores": vm.direct_cores,
                    "borrowed_cores": vm.borrowed_cores,
                    "lent_cores": vm.lent_cores,
                    "reserve_replacement_cores": (
                        vm.reserve_replacement_cores
                    ),
                    "used_cores": vm.used_cores,
                    "reserved_job_cores": vm.reserved_job_cores,
                    "busy_cores": vm.busy_cores,
                    "total_capacity": vm.total_capacity,
                    "available_for_jobs": vm.available_for_jobs,
                    "lendable_cores": vm.lendable_cores,
                }
                for vm_id, vm in self._vms.items()
            },
            "lending": self.lending_manager.snapshot(),
        }

    def _get_vm(self, vm_id: str) -> VMResourceState:
        state = self._vms.get(vm_id)

        if state is None:
            raise VMNotFoundError(f"VM is not registered: {vm_id}")

        return state

    @staticmethod
    def _validate_core_count(cores: int) -> None:
        if not isinstance(cores, int) or isinstance(cores, bool):
            raise TypeError("cores must be an integer")

        if cores <= 0:
            raise ValueError("cores must be greater than zero")
