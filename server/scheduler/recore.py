
"""
recore.py

ReCore resource-aware scheduling algorithm.

Scheduling policy:
    1. Examine waiting jobs in submission order.
    2. Use the requesting VM's available capacity first.
    3. Allocate uncommitted host capacity if necessary.
    4. Obtain remaining capacity through reserve-backed
       recursive lending.
    5. Dispatch only when the complete request is secured.
    6. Skip infeasible jobs and continue checking the queue.

Resource ownership and lending relationships are maintained
by ResourceManager, ReservePool, and LendingManager.
"""

from itertools import count
from threading import RLock
from typing import Any

from server.scheduler.base import BaseScheduler
from server.resources.resource_manager import (
    ResourceManager,
    ResourceManagerError,
    InsufficientHostResourcesError,
    InsufficientVMResourcesError,
)
from server.resources.lending_manager import LendingError
from server.resources.reserve_pool import ReservePoolError


class ReCoreScheduler(BaseScheduler):
    """Resource-aware scheduler using recursive resource lending."""

    # ReCore skips a job that does not fit and tries later ones.
    stop_at_first_blocked = False

    def __init__(self, resource_manager: ResourceManager):
        super().__init__(name="ReCore")

        self.resource_manager = resource_manager

        # Tracks the resources assigned to each job.
        self._job_allocations: dict[str, dict[str, Any]] = {}

        self._lock = RLock()

        # Loan IDs must never repeat: a rolled-back loan keeps its ID, so
        # reusing it would stop that job ever borrowing from that VM again.
        self._loan_numbers = count()

    def schedule(self, pending_jobs: list[Any], resource_state: Any = None) -> list[Any]:
        """
        Schedule all currently feasible jobs.

        Jobs that cannot obtain their complete requested
        capacity remain pending.

        Returns:
            Jobs successfully allocated, in dispatch order.
        """

        scheduled_jobs = []

        with self._lock:
            for job in pending_jobs:
                job_request = self._get_request(job)

                job_id = self._get_field(job_request, "job_id")
                vm_id = self._get_field(job_request, "user_vm_id")
                requested = self._get_field(job_request, "requested_vcpus")

                if not job_id or not vm_id:
                    continue

                if not isinstance(requested, int) or isinstance(requested, bool) or requested <= 0:
                    continue

                if job_id in self._job_allocations:
                    continue

                if not self._vm_exists(vm_id):
                    continue

                allocation = self._allocate_job(job_id=job_id, vm_id=vm_id, requested_cores=requested)

                if allocation is None:
                    if self.stop_at_first_blocked:
                        break
                    continue

                self._job_allocations[job_id] = allocation

                scheduled_jobs.append(job)

        return scheduled_jobs

    def _allocate_job(self, job_id: str, vm_id: str, requested_cores: int) -> dict | None:
        """
        Secure the complete resource request.

        Existing VM capacity is used first. Additional capacity
        is obtained from unallocated host cores and then from
        other VMs through the lending mechanism.

        All partial allocations are rolled back if the full
        request cannot be secured.
        """

        vm = self.resource_manager.get_vm_state(vm_id)

        limit = self.resource_manager.max_vm_cores

        if limit is not None and vm.reserved_job_cores + requested_cores > limit:
            return None

        existing_available = vm.available_for_jobs

        existing_cores = min(requested_cores, existing_available)
        remaining = requested_cores - existing_cores

        allocation = {
            "job_id": job_id,
            "vm_id": vm_id,
            "requested_cores": requested_cores,
            "existing_cores": existing_cores,
            "direct_cores": 0,
            "loan_ids": [],
            "reservation_registered": False,
        }

        if remaining == 0:
            self.resource_manager.reserve_job_cores(vm_id, requested_cores)

            allocation["reservation_registered"] = True

            return allocation

        try:
            # First use unallocated host capacity.
            direct_cores = min(remaining, self.resource_manager.available_host_cores)

            if direct_cores > 0:
                self.resource_manager.allocate_direct(vm_id, direct_cores)

                allocation["direct_cores"] = direct_cores
                remaining -= direct_cores

            # Then obtain capacity through other VMs.
            if remaining > 0:
                loan_ids = self._obtain_lent_resources(job_id=job_id, borrower_vm_id=vm_id, required_cores=remaining)

                if loan_ids is None:
                    self._rollback_allocation(allocation)
                    return None

                allocation["loan_ids"].extend(loan_ids)

                # Who lent how many, for monitoring and replay.
                lending = self.resource_manager.lending_manager
                allocation["loans"] = [
                    {"lender": lending.get_loan(i).lender_vm_id, "cores": lending.get_loan(i).cores}
                    for i in loan_ids
                ]

            # Register the complete job reservation only after all
            # required resources have been secured.
            self.resource_manager.reserve_job_cores(vm_id, requested_cores)

            allocation["reservation_registered"] = True

            return allocation

        except (ResourceManagerError, LendingError, ReservePoolError):
            self._rollback_allocation(allocation)
            return None

    def _obtain_lent_resources(self, job_id: str, borrower_vm_id: str, required_cores: int) -> list[str] | None:
        """
        Obtain capacity from existing VMs.

        Borrowed capacity is considered before a VM's own
        baseline/direct capacity so recursive lending can
        preserve the original ownership chain.

        Original lenders require reserve-backed replacement.
        Downstream lenders reuse an existing parent loan.
        """

        snapshot = self.resource_manager.snapshot()
        vm_snapshots = snapshot["vms"]

        candidates = []

        for lender_id, state in vm_snapshots.items():
            # A powered-off or silent VM must not lend.
            if lender_id == borrower_vm_id or not state["online"]:
                continue

            lendable = state["lendable_cores"]

            if lendable > 0:
                candidates.append((lender_id, lendable))

        # Prefer VMs with more lendable capacity to reduce
        # the number of separate lending relationships.
        candidates.sort(key=lambda item: item[1], reverse=True)

        remaining = required_cores
        created_loans = []

        active_loans = (self.resource_manager.lending_manager.get_active_loans())

        for lender_id, _ in candidates:
            if remaining <= 0:
                break

            lender = self.resource_manager.get_vm_state(lender_id)

            # Conservatively estimate borrowed capacity that
            # can be lent onward. Usage is deducted to avoid
            # lending capacity already occupied by workloads.
            occupied_cores = max(lender.used_cores, lender.reserved_job_cores)

            borrowed_available = max(0, lender.borrowed_cores - occupied_cores)

            # First, try to lend capacity backed by an
            # existing incoming loan.
            incoming_loans = [
                loan for loan in active_loans
                if loan.borrower_vm_id == lender_id
                and loan.active
            ]

            for parent_loan in incoming_loans:
                if remaining <= 0 or borrowed_available <= 0:
                    break

                active_children = sum(
                    child.cores
                    for child in active_loans
                    if child.parent_loan_id == parent_loan.loan_id
                    and child.active
                )

                parent_available = max(0, parent_loan.cores - active_children)

                amount = min(remaining, borrowed_available, parent_available, lender.lendable_cores)

                if amount <= 0:
                    continue

                loan_id = f"{job_id}_{lender_id}_CHILD_{next(self._loan_numbers)}"

                self.resource_manager.create_lending(
                    loan_id=loan_id,
                    lender_vm_id=lender_id,
                    borrower_vm_id=borrower_vm_id,
                    cores=amount,
                    parent_loan_id=parent_loan.loan_id,
                )

                created_loans.append(loan_id)
                remaining -= amount
                borrowed_available -= amount

            if remaining <= 0:
                break

            # Next, consider the lender's own baseline/direct
            # capacity. Such lending requires new reserve backing.
            active_loans = (self.resource_manager.lending_manager.get_active_loans())

            own_root_lent = sum(loan.cores for loan in active_loans if loan.lender_vm_id == lender_id and loan.parent_loan_id is None)

            # lendable_cores already allows for what is busy.
            own_capacity = max(0, lender.baseline_cores + lender.direct_cores - own_root_lent)

            amount = min(remaining, own_capacity, lender.lendable_cores)

            if amount <= 0:
                continue

            loan_id = f"{job_id}_{lender_id}_ROOT_{next(self._loan_numbers)}"

            try:
                self.resource_manager.create_lending(
                    loan_id=loan_id,
                    lender_vm_id=lender_id,
                    borrower_vm_id=borrower_vm_id,
                    cores=amount,
                )
            except (LendingError, ReservePoolError):
                continue

            created_loans.append(loan_id)
            remaining -= amount

        if remaining > 0:
            # The request cannot be fully satisfied.
            # Undo the loans created during this attempt.
            for loan_id in reversed(created_loans):
                self.resource_manager.return_lending(loan_id)

            return None

        return created_loans

    def release_job(self, job_id: str) -> dict:
        """
        Release resources held by a completed or failed job.

        Loans are returned in reverse creation order.
        """

        with self._lock:
            allocation = self._job_allocations.get(job_id)

            if allocation is None:
                raise KeyError(f"No allocation found for job: {job_id}")

            vm_id = allocation["vm_id"]
            # Release the job commitment before returning its resources.
            if allocation.get("reservation_registered", False):
                self.resource_manager.release_job_cores(allocation["vm_id"], allocation["requested_cores"])

                allocation["reservation_registered"] = False

            # Return lending relationships in reverse order.
            for loan_id in reversed(allocation["loan_ids"]):
                self.resource_manager.return_lending(loan_id)

            # Return directly allocated host cores.
            direct_cores = allocation["direct_cores"]

            if direct_cores > 0:
                self.resource_manager.release_direct(vm_id, direct_cores)


            del self._job_allocations[job_id]

            return allocation

    def get_job_allocation(self, job_id: str) -> dict:
        """Retrieve the allocation associated with a job."""

        with self._lock:
            if job_id not in self._job_allocations:
                raise KeyError(f"No allocation found for job: {job_id}")

            return dict(self._job_allocations[job_id])

    def get_scheduled_jobs(self) -> list[str]:
        """Return IDs of jobs currently holding allocations."""

        with self._lock:
            return list(self._job_allocations.keys())

    def _rollback_allocation(self, allocation: dict) -> None:
        """Undo partial resource allocation."""

        for loan_id in reversed(allocation["loan_ids"]):
            self.resource_manager.return_lending(loan_id)

        if allocation["direct_cores"] > 0:
            self.resource_manager.release_direct(allocation["vm_id"], allocation["direct_cores"])

    def _vm_exists(self, vm_id: str) -> bool:
        return vm_id in self.resource_manager.snapshot()["vms"]

    @staticmethod
    def _get_request(job: Any) -> Any:
        """Accept either a JobRequest or a JobRecord."""

        return getattr(job, "request", job)

    @staticmethod
    def _get_field(obj: Any, field: str) -> Any:
        if isinstance(obj, dict):
            return obj.get(field)

        return getattr(obj, field, None)
