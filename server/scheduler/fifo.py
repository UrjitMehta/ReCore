
"""
fifo.py

First-In, First-Out (FIFO) scheduling baseline.

Scheduling policy:
    1. Examine waiting jobs in submission order, across all VMs.
    2. Give each job the VM's own capacity, then uncommitted
       host capacity. FIFO never borrows from other VMs.
    3. Stop at the first job that does not fit; later jobs wait.

Resource accounting and release are shared with ReCore so the
two policies can be compared on the same infrastructure.
"""

from server.scheduler.recore import ReCoreScheduler


class FIFOScheduler(ReCoreScheduler):
    """Strict submission-order scheduling without lending."""

    stop_at_first_blocked = True

    def __init__(self, resource_manager):
        super().__init__(resource_manager)
        self.name = "FIFO"

    def can_ever_fit(self, vm_id: str, cores: int) -> bool:
        """
        Whether a request could be met on an idle system.

        A job that never fits would block the queue forever.
        """

        rm = self.resource_manager
        vms = rm.snapshot()["vms"]

        unassigned = (
            rm.host_total_cores
            - rm.reserve_pool.total_cores
            - sum(vm["baseline_cores"] for vm in vms.values())
        )

        return cores <= vms[vm_id]["baseline_cores"] + unassigned

    def _obtain_lent_resources(self, job_id: str, borrower_vm_id: str, required_cores: int) -> None:
        """FIFO does not borrow."""

        return None
