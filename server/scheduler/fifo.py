
"""
fifo.py

First-In, First-Out (FIFO) scheduling baseline.

Jobs are dispatched in the same order in which they
entered the JobManager queue.
"""

from typing import Any

from server.scheduler.base import BaseScheduler


class FIFOScheduler(BaseScheduler):
    """
    FIFO scheduling implementation.

    The JobManager maintains submission order.
    FIFO therefore returns pending jobs without
    changing their order.
    """

    def __init__(self):
        super().__init__(name="FIFO")

    def schedule(self, pending_jobs: list[Any], resource_state: Any) -> list[Any]:
        """
        Return pending jobs in their original submission order.

        Resource state is accepted to maintain the common
        scheduler interface, but FIFO does not use it to
        rank jobs.
        """

        return list(pending_jobs)
