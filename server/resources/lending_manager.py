
"""
lending_manager.py

Tracks resource lending relationships between user VMs.

Supports recursive lending:

    VM A -> VM B -> VM C

The original lending VM receives reserve-backed replacement
capacity. A downstream borrower may lend onward the capacity
it controls, but cannot independently access the reserve pool.

Resources must be returned in reverse lending order.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock

from server.resources.reserve_pool import (ReservePool, ReservePoolError)


class LendingError(Exception):
    """Base exception for lending operations."""


class InvalidLoanError(LendingError):
    """Raised when a loan operation is invalid."""


class LoanDependencyError(LendingError):
    """Raised when a loan has active downstream dependencies."""


@dataclass
class LoanRecord:
    """Represents one resource-lending relationship."""

    loan_id: str
    lender_vm_id: str
    borrower_vm_id: str
    cores: int

    parent_loan_id: str | None = None
    reserve_reservation_id: str | None = None

    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    active: bool = True
    child_loan_ids: list[str] = field(default_factory=list)


class LendingManager:
    """
    Maintains the lending tree and its resource dependencies.

    Root loans:
        Require reserve-backed replacement capacity.

    Child loans:
        Re-lend capacity received through an existing loan.
        They inherit the original reserve backing and do not
        independently reserve additional reserve-pool cores.
    """

    def __init__(self, reserve_pool: ReservePool):
        self.reserve_pool = reserve_pool
        self._loans: dict[str, LoanRecord] = {}
        self._lock = RLock()

    def create_loan(self, loan_id: str, lender_vm_id: str, borrower_vm_id: str, cores: int, parent_loan_id: str | None = None) -> LoanRecord:
        """
        Create a lending relationship.

        For a root loan, reserve capacity is secured before
        the lending relationship is committed.

        For a child loan, the parent loan must belong to the
        same lender-borrower chain.
        """

        if not loan_id or not lender_vm_id or not borrower_vm_id:
            raise ValueError("Loan and VM identifiers cannot be empty")

        if lender_vm_id == borrower_vm_id:
            raise ValueError("A VM cannot lend resources to itself")

        if not isinstance(cores, int) or isinstance(cores, bool):
            raise TypeError("cores must be an integer")

        if cores <= 0:
            raise ValueError("cores must be greater than zero")

        with self._lock:
            if loan_id in self._loans:
                raise InvalidLoanError(f"Loan already exists: {loan_id}")

            parent = None

            if parent_loan_id is not None:
                parent = self._loans.get(parent_loan_id)

                if parent is None or not parent.active:
                    raise InvalidLoanError(f"Parent loan is not active: {parent_loan_id}")

                if parent.borrower_vm_id != lender_vm_id:
                    raise InvalidLoanError("Child lender must be the parent loan's borrower")

                committed_child_cores = sum(
                    self._loans[child_id].cores
                    for child_id in parent.child_loan_ids
                    if self._loans[child_id].active
                )

                remaining = parent.cores - committed_child_cores

                if cores > remaining:
                    raise InvalidLoanError(
                        f"Parent loan has only {remaining} "
                        f"cores available for onward lending"
                    )

            reservation_id = None

            # Only original lenders receive reserve-backed
            # replacement capacity.
            if parent is None:
                reservation_id = f"RESERVE_{loan_id}"

                try:
                    self.reserve_pool.reserve(reservation_id, cores)

                except ReservePoolError:
                    raise

            record = LoanRecord(
                loan_id=loan_id,
                lender_vm_id=lender_vm_id,
                borrower_vm_id=borrower_vm_id,
                cores=cores,
                parent_loan_id=parent_loan_id,
                reserve_reservation_id=reservation_id,
            )

            self._loans[loan_id] = record

            if parent is not None:
                parent.child_loan_ids.append(loan_id)

            return record

    def return_loan(self, loan_id: str) -> int:
        """
        Return a loan to its immediate lender.

        A parent loan cannot be returned until all its active
        child loans have been returned.

        Root-loan returns also release the corresponding
        reserve-backed replacement capacity.
        """

        with self._lock:
            record = self._loans.get(loan_id)

            if record is None or not record.active:
                raise InvalidLoanError(f"Loan is not active: {loan_id}")

            active_children = [
                child_id
                for child_id in record.child_loan_ids
                if self._loans[child_id].active
            ]

            if active_children:
                raise LoanDependencyError(f"Return child loans first: {active_children}")

            # Release reserve capacity only for the original
            # lending relationship.
            if record.reserve_reservation_id is not None:
                self.reserve_pool.release(record.reserve_reservation_id)

            record.active = False

            return record.cores

    def get_loan(self, loan_id: str) -> LoanRecord:
        """Retrieve a loan record."""

        with self._lock:
            record = self._loans.get(loan_id)

            if record is None:
                raise InvalidLoanError(f"Unknown loan: {loan_id}")

            return record

    def get_active_loans(self) -> list[LoanRecord]:
        """Return all currently active loans."""

        with self._lock:
            return [
                record
                for record in self._loans.values()
                if record.active
            ]

    def snapshot(self) -> dict:
        """Return a summary of the active lending relationships."""

        with self._lock:
            active_loans = self.get_active_loans()

            return {
                "active_loan_count": len(active_loans),
                "active_loans": [
                    {
                        "loan_id": loan.loan_id,
                        "lender": loan.lender_vm_id,
                        "borrower": loan.borrower_vm_id,
                        "cores": loan.cores,
                        "parent_loan_id": loan.parent_loan_id,
                        "reserve_backed": (
                            loan.reserve_reservation_id is not None
                        ),
                    }
                    for loan in active_loans
                ],
            }
