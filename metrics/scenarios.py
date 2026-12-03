"""Scenario and scheduler definitions shared by the runner, GUI and report."""

BUDGET = 16          # cores each scheduler shares between the eight users
VM_MAX_VCPUS = 8     # VirtualBox maximum configured on every User VM
JOB_ASKS, JOB_USES = 2, 2

SCENARIOS = {
    "overask-all": {
        "title": "All users busy, asking more than they use",
        "summary": "All 8 users each submit 3 training jobs. Every job asks for 2 cores but computes on only 1.",
        "jobs": 24,
        "minutes": 18,
    },
}

# name: (server scheduler, reserve cores, cores per VM, extra server options)
# --spike-buffer: reserved cores a job is not using may be given to a waiting
# job, keeping this many back.
POLICIES = {
    "FIFO": ("FIFO", 0, 2, []),
    "ReCore": ("ReCore", 8, 1, ["--spike-buffer", "2"]),
}

POLICY_RULES = {
    "FIFO": "2 fixed cores per user, strict submission order, no borrowing.",
    "ReCore": "1 core per user plus an 8-core reserve. Idle cores are lent and replaced from the reserve. "
              "Cores a job reserved but is not using may also be given to a waiting job (2 kept back), "
              "so more than 16 cores can be promised.",
}
