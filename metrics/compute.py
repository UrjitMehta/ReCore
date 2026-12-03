"""
compute.py

Metrics for one experiment run, from the workload and the server's job list.
"""

from datetime import datetime

from metrics.scenarios import BUDGET


def _time(value):
    return datetime.fromisoformat(value) if value else None


def _mean(values):
    return round(sum(values) / len(values), 1) if values else None


def summarize(workload_jobs: list[dict], records: list[dict]) -> dict:
    """
    workload_jobs: jobs that were meant to be submitted.
    records: entries from GET /jobs for the same run.

    A workload job with no server record was refused at submission.
    """

    done = [r for r in records if r["status"] == "completed"]

    waits = [(_time(r["started_at"]) - _time(r["queued_at"])).total_seconds() for r in done]
    turnarounds = [(_time(r["completed_at"]) - _time(r["queued_at"])).total_seconds() for r in done]
    dispatch = [(_time(r["started_at"]) - _time(r["allocated_at"])).total_seconds() for r in done]
    core_seconds = sum(
        r["requested_vcpus"] * (_time(r["completed_at"]) - _time(r["started_at"])).total_seconds()
        for r in done
    )

    makespan = None
    if done:
        makespan = (
            max(_time(r["completed_at"]) for r in done) - min(_time(r["queued_at"]) for r in records)
        ).total_seconds()

    return {
        "jobs requested": len(workload_jobs),
        "completed": len(done),
        "refused": len(workload_jobs) - len(records),
        "failed": sum(r["status"] == "failed" for r in records),
        "unfinished": sum(r["status"] not in ("completed", "failed") for r in records),
        "avg waiting time (s)": _mean(waits),
        "max waiting time (s)": round(max(waits), 1) if waits else None,
        "avg turnaround time (s)": _mean(turnarounds),
        "avg dispatch overhead (s)": _mean(dispatch),
        "makespan (s)": round(makespan, 1) if makespan else None,
        "throughput (jobs/min)": round(len(done) * 60 / makespan, 2) if makespan else None,
        "core-seconds delivered": round(core_seconds),
        "core utilisation (%)": round(100 * core_seconds / (BUDGET * makespan), 1) if makespan else None,
        "jobs that borrowed": sum(bool(r["allocation"].get("loan_ids")) for r in records),
    }


def job_rows(records: list[dict]) -> list[dict]:
    """One flat row per job, with times in seconds from the run's first request."""

    if not records:
        return []

    start = min(_time(r["queued_at"]) for r in records)
    since = lambda value: round((_time(value) - start).total_seconds(), 1) if value else None
    rows = []

    for r in records:
        queued, started, ended = since(r["queued_at"]), since(r.get("started_at")), since(r.get("completed_at"))
        rows.append({
            "job": r["job_id"].split("-User", 1)[-1] if "-User" not in r["job_id"] else "User" + r["job_id"].split("-User", 1)[1],
            "user": r["user_vm_id"],
            "cores asked": r["requested_vcpus"],
            "status": r["status"],
            "queued (s)": queued,
            "started (s)": started,
            "finished (s)": ended,
            "waited (s)": round(started - queued, 1) if started is not None else None,
            "ran (s)": round(ended - started, 1) if started is not None and ended is not None else None,
            "borrowed from": ", ".join(loan.split("_")[1] for loan in r["allocation"].get("loan_ids", [])),
        })

    return sorted(rows, key=lambda row: row["queued (s)"])


def mean_run_time(rows: list[dict]) -> float | None:
    return _mean([row["ran (s)"] for row in rows if row["status"] == "completed"])


def change_percent(baseline, value) -> float | None:
    """How far value is from baseline, in percent."""

    if not baseline or value is None:
        return None

    return round(100 * (value - baseline) / baseline, 1)


def comparability(results: dict) -> tuple[bool, str]:
    """
    Identical jobs should take similar time under every scheduler. If not,
    something else (host load, open VM sessions) distorted the run.
    """

    times = {name: mean_run_time(job_rows(data["jobs"])) for name, data in results.items()}
    known = [value for value in times.values() if value]

    if len(known) < 2:
        return False, "Not enough completed jobs to check that the runs are comparable."

    spread = 100 * (max(known) - min(known)) / min(known)
    detail = ", ".join(f"{name} {value:g} s" for name, value in times.items() if value)

    if spread <= 10:
        return True, f"Average job run time agrees within {spread:.0f}% ({detail})."

    return False, f"Average job run time differs by {spread:.0f}% ({detail}), so do not rely on this comparison."
