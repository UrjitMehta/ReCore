
"""
base.py

Common scheduler interface for ReCore.

All scheduling algorithms must implement the same interface.
This allows FIFO and ReCore to use the same job-management,
resource-coordination, and execution infrastructure.
"""

from abc import ABC, abstractmethod
from typing import Any


class BaseScheduler(ABC):
    """
    Abstract interface for all scheduling algorithms.
    """

    def __init__(self, name: str):
        self.name = name

    @abstractmethod
    def schedule(self, pending_jobs: list[Any], resource_state: Any) -> list[Any]:
        """
        Select and order jobs for execution.

        Parameters
        ----------
        pending_jobs:
            Jobs currently waiting for scheduling.

        resource_state:
            Current resource information supplied by the
            resource-management layer.

        Returns
        -------
        list[Any]:
            Jobs selected for dispatch, in scheduling order.
        """
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(name={self.name!r})"
