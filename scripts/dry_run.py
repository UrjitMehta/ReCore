"""
Dry run: exercise the real FIFO and ReCore schedulers without any VMs.

    python -m scripts.dry_run

Nothing is executed or resized; only core accounting is performed.
"""

from common.models import JobRequest
from server.job_manager import JobManager
from server.resources.resource_manager import ResourceManager
from server.scheduler.fifo import FIFOScheduler
from server.scheduler.recore import ReCoreScheduler

USERS = [f"User{n}" for n in range(1, 9)]


def build(scheduler, reserve, per_user, **options):
    resources = ResourceManager(16, reserve, max_vm_cores=8, **options)
    for user in USERS:
        resources.register_vm(user, per_user)
    return resources, JobManager(scheduler(resources))


def submit(jobs, job_id, user, cores):
    jobs.submit_job(JobRequest(job_id, user, "dry-run", cores))
    jobs.schedule_pending()


def finish(jobs, job_id):
    jobs.mark_running(job_id)
    jobs.complete_job(job_id)
    jobs.schedule_pending()


def describe(jobs, job_id):
    record = jobs.get_job(job_id)
    if record.status.value != "allocated":
        return f"{job_id} {record.status.value}"
    allocation = record.allocation
    parts = [f"{allocation['existing_cores']} own"]
    if allocation["direct_cores"]:
        parts.append(f"{allocation['direct_cores']} reused idle")
    if allocation.get("loans"):
        lenders = ", ".join(loan["lender"] for loan in allocation["loans"])
        parts.append(f"{sum(l['cores'] for l in allocation['loans'])} borrowed from {lenders}")
    return f"{job_id} started: " + " + ".join(parts)


def trace():
    print("TRACE 1: ReCore (8 users with 1 core each, 8-core reserve)\n")
    resources, jobs = build(ReCoreScheduler, 8, 1)
    steps = [
        ("User1 asks 2 cores (job A)", lambda: submit(jobs, "A", "User1", 2), ["A"]),
        ("User3 asks 4 cores (job B)", lambda: submit(jobs, "B", "User3", 4), ["B"]),
        ("User5 asks 8 cores (job C)", lambda: submit(jobs, "C", "User5", 8), ["C"]),
        ("Job A finishes", lambda: finish(jobs, "A"), ["C"]),
        ("Job B finishes", lambda: finish(jobs, "B"), ["C"]),
        ("Job C finishes", lambda: finish(jobs, "C"), []),
    ]
    for number, (title, action, watch) in enumerate(steps, start=1):
        action()
        loans = len(resources.lending_manager.get_active_loans())
        print(f"Step {number}: {title}")
        for job_id in watch:
            print(f"        {describe(jobs, job_id)}")
        print(f"        reserve free {resources.reserve_pool.available_cores}/8, active loans {loans}")

    print("\nTRACE 2: the same requests under FIFO (2 fixed cores per user)\n")
    resources, jobs = build(FIFOScheduler, 0, 2)
    for job_id, user, cores in (("A", "User1", 2), ("B", "User3", 4), ("C", "User5", 8)):
        if jobs.scheduler.can_ever_fit(user, cores):
            submit(jobs, job_id, user, cores)
            print(f"{user} asks {cores} cores: {describe(jobs, job_id)}")
        else:
            print(f"{user} asks {cores} cores: refused, FIFO can never give one user more than 2")

    print("\nTRACE 3: ReCore reusing idle cores (every user holds 2 cores but uses 1)\n")
    resources, jobs = build(ReCoreScheduler, 8, 1, spike_buffer=2)
    for n, user in enumerate(USERS, start=1):
        submit(jobs, f"J{n}", user, 2)
    submit(jobs, "K", "User1", 2)
    print(f"8 jobs running, 16 cores promised. Ninth job: {describe(jobs, 'K')}")
    for user in USERS:
        resources.get_vm_state(user).busy_cores = 1  # what the agents would report
    jobs.schedule_pending()
    promised = sum(resources.get_vm_state(u).reserved_job_cores for u in USERS)
    print(f"After usage reports:              {describe(jobs, 'K')}")
    print(f"Cores promised: {promised}")


def check(title, condition):
    print(f"  {'PASS' if condition else 'FAIL'}  {title}")
    return condition


def tests():
    print("\nCHECKS\n")
    results = []

    resources, jobs = build(ReCoreScheduler, 8, 1)
    submit(jobs, "big", "User1", 8)
    submit(jobs, "next", "User2", 8)
    results.append(check("a job gets its complete request or waits",
                         jobs.get_job("next").status.value == "queued"))
    results.append(check("without reuse, cores promised stay within the 16-core budget",
                         sum(resources.get_vm_state(u).reserved_job_cores for u in USERS) <= 16))
    finish(jobs, "big")
    results.append(check("a waiting job starts once cores are released",
                         jobs.get_job("next").status.value == "allocated"))
    finish(jobs, "next")
    results.append(check("all loans and reserve cores are returned",
                         not resources.lending_manager.get_active_loans()
                         and resources.reserve_pool.available_cores == 8))

    resources, jobs = build(FIFOScheduler, 0, 2)
    submit(jobs, "first", "User1", 2)
    submit(jobs, "blocked", "User1", 2)
    submit(jobs, "behind", "User2", 1)
    results.append(check("FIFO keeps strict order and never borrows",
                         jobs.get_job("behind").status.value == "queued"
                         and not resources.lending_manager.get_active_loans()))

    resources, jobs = build(ReCoreScheduler, 8, 1, heartbeat_timeout=15)
    resources.record_heartbeat("User1")
    submit(jobs, "alone", "User1", 2)
    results.append(check("a VM that is switched off cannot lend",
                         jobs.get_job("alone").status.value == "queued"))

    print(f"\n{sum(results)} of {len(results)} checks passed")
    return all(results)


def main():
    trace()
    raise SystemExit(0 if tests() else 1)


if __name__ == "__main__":
    main()
