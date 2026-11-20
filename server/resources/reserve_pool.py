
"""
reserve_pool.py

Windows Server-controlled logical CPU reserve pool.

The reserve pool provides replacement capacity to VMs
that lend their underutilized resources to other VMs.

Borrowing VMs cannot access this pool directly.
"""

from threading import RLock


class ReservePoolError(Exception):
    """Base exception for reserve-pool operations."""


class InsufficientReserveError(ReservePoolError):
    """Raised when the reserve pool lacks sufficient cores."""


class InvalidReservationError(ReservePoolError):
    """Raised for invalid or unknown reservations."""


class ReservePool:
    """
    Thread-safe logical CPU reserve pool.

    total_cores:
        Total cores configured for the reserve pool.

    Reserved cores:
        Cores temporarily assigned to lending VMs as
        replacement capacity.
    """

    def __init__(self, total_cores: int):
        if not isinstance(total_cores, int) or isinstance(total_cores, bool):
            raise TypeError("total_cores must be an integer")

        if total_cores < 0:
            raise ValueError("total_cores cannot be negative")

        self._total_cores = total_cores
        self._reservations: dict[str, int] = {}
        self._lock = RLock()

    @property
    def total_cores(self) -> int:
        return self._total_cores

    @property
    def reserved_cores(self) -> int:
        with self._lock:
            return sum(self._reservations.values())

    @property
    def available_cores(self) -> int:
        with self._lock:
            return self._total_cores - sum(self._reservations.values())

    def reserve(self, reservation_id: str, cores: int) -> None:
        """
        Reserve cores for a lending VM.

        A reservation is identified by a unique ID so that
        the same capacity cannot be reserved twice.
        """

        if not reservation_id:
            raise ValueError("reservation_id cannot be empty")

        if not isinstance(cores, int) or isinstance(cores, bool):
            raise TypeError("cores must be an integer")

        if cores <= 0:
            raise ValueError("cores must be greater than zero")

        with self._lock:
            if reservation_id in self._reservations:
                raise InvalidReservationError(f"Reservation already exists: {reservation_id}")

            available = self._total_cores - sum(self._reservations.values())

            if cores > available:
                raise InsufficientReserveError(
                    f"Requested {cores} cores, "
                    f"but only {available} are available."
                )

            self._reservations[reservation_id] = cores

    def release(self, reservation_id: str) -> int:
        """
        Release a reservation and return its cores to the pool.

        Returns the number of cores released.
        """

        with self._lock:
            if reservation_id not in self._reservations:
                raise InvalidReservationError(f"Unknown reservation: {reservation_id}")

            return self._reservations.pop(reservation_id)

    def get_reservation(self, reservation_id: str) -> int:
        """Return the number of cores held by a reservation."""

        with self._lock:
            if reservation_id not in self._reservations:
                raise InvalidReservationError(f"Unknown reservation: {reservation_id}")

            return self._reservations[reservation_id]

    def snapshot(self) -> dict:
        """Return a consistent view of the reserve pool."""

        with self._lock:
            reserved = sum(self._reservations.values())

            return {
                "total_cores": self._total_cores,
                "reserved_cores": reserved,
                "available_cores": self._total_cores - reserved,
                "reservations": dict(self._reservations),
            }
