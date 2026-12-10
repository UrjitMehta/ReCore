"""
Build a self-contained HTML report (opens in any browser, prints to PDF).
"""

from datetime import datetime
from html import escape

from metrics.compute import change_percent, comparability, job_rows
from metrics.scenarios import BUDGET, POLICY_RULES, SCENARIOS

COLORS = {"FIFO": "#f47230", "ReCore": "#257de0"}

# label, summary key, True when a lower value is better
METRICS = [
    ("Jobs completed", "completed", False),
    ("Jobs failed", "failed", True),
    ("Average waiting time (s)", "avg waiting time (s)", True),
    ("Longest wait (s)", "max waiting time (s)", True),
    ("Average turnaround time (s)", "avg turnaround time (s)", True),
    ("Time to finish all jobs (s)", "makespan (s)", True),
    ("Throughput (jobs/min)", "throughput (jobs/min)", False),
    ("Start-up overhead per job (s)", "avg dispatch overhead (s)", True),
    ("Peak cores promised", "peak cores promised", False),
    ("Jobs that borrowed cores", "jobs that borrowed", False),
]


def headline(results: dict) -> list[str]:
    """Plain statements computed from the data, including where ReCore is worse."""

    if "FIFO" not in results:
        return []

    base = results["FIFO"]["summary"]
    lines = []
    for policy in (p for p in results if p != "FIFO"):
        parts = []
        for label, key, lower_is_better in (
            ("average waiting time", "avg waiting time (s)", True),
            ("average turnaround time", "avg turnaround time (s)", True),
            ("time to finish all jobs", "makespan (s)", True),
            ("start-up overhead", "avg dispatch overhead (s)", True),
        ):
            change = change_percent(base.get(key), results[policy]["summary"].get(key))
            if change is None:
                continue
            if abs(change) < 3:
                parts.append(f"{label} about the same")
            else:
                better = (change < 0) == lower_is_better
                parts.append(f"{label} {abs(change):.0f}% {'lower' if change < 0 else 'higher'}"
                             f" ({'better' if better else 'worse'})")
        lines.append(f"{policy} compared with FIFO: " + "; ".join(parts) + ".")
    return lines


def _bars(results: dict, key: str, title: str) -> str:
    values = {p: d["summary"].get(key) or 0 for p, d in results.items()}
    top = max(values.values()) or 1
    rows = "".join(
        f'<text x="0" y="{18 + i * 28}">{escape(p)}</text>'
        f'<rect x="130" y="{6 + i * 28}" width="{430 * v / top:.1f}" height="16" rx="4" fill="{COLORS[p]}"/>'
        f'<text x="{138 + 430 * v / top:.1f}" y="{18 + i * 28}">{v:g}</text>'
        for i, (p, v) in enumerate(values.items()))
    return (f"<figure><figcaption>{escape(title)}</figcaption>"
            f'<svg viewBox="0 0 640 {len(values) * 28 + 4}" width="100%">{rows}</svg></figure>')


def _table(header: list[str], rows: list[list]) -> str:
    head = "".join(f"<th>{escape(str(h))}</th>" for h in header)
    body = "".join("<tr>" + "".join(f"<td>{escape('' if c is None else str(c))}</td>" for c in row) + "</tr>"
                   for row in rows)
    return f'<div class="wide"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _section(run: dict, results: dict) -> str:
    scenario = SCENARIOS[run["scenario"]]
    comparable, note = comparability(results)
    policies = list(results)

    rows = []
    for label, key, lower in METRICS:
        row = [label] + [results[p]["summary"].get(key) for p in policies]
        change = change_percent(results.get("FIFO", {}).get("summary", {}).get(key),
                                results.get("ReCore", {}).get("summary", {}).get(key))
        row.append("" if change is None else f"{change:+.1f}%")
        rows.append(row)

    parts = [
        f"<h2>{escape(scenario['title'])}</h2>",
        f"<p>{escape(scenario['summary'])}</p>",
        f"<p class='meta'>Run {escape(run['id'])}, started {escape(str(run.get('started')))}.</p>",
        "<ul>" + "".join(f"<li>{escape(line)}</li>" for line in headline(results)) + "</ul>",
        f"<p class='{'ok' if comparable else 'warn'}'>{'Check passed: ' if comparable else 'Warning: '}{escape(note)}</p>",
        _table(["Metric"] + policies + ["ReCore vs FIFO"], rows),
        _bars(results, "avg waiting time (s)", "Average waiting time (s), lower is better"),
        _bars(results, "avg turnaround time (s)", "Average turnaround time (s), lower is better"),
        _bars(results, "makespan (s)", "Time to finish all jobs (s), lower is better"),
    ]
    for policy in policies:
        jobs = job_rows(results[policy]["jobs"])
        if jobs:
            parts.append(f"<h3>Jobs under {escape(policy)}</h3>")
            parts.append(_table(list(jobs[0]), [list(job.values()) for job in jobs]))
    return "".join(parts)


def build_report(runs: list[tuple[dict, dict]]) -> str:
    """runs: [(run metadata, {policy: results})]"""

    used = [p for p in POLICY_RULES if any(p in results for _, results in runs)]
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ReCore evaluation report</title>
<style>
 body {{ font: 14px/1.5 "Segoe UI", system-ui, sans-serif; color: #191919; background: #fff; max-width: 960px; margin: 0 auto; padding: 24px; }}
 h1 {{ margin-bottom: 0; }} h2 {{ border-bottom: 2px solid #e5e5e5; padding-bottom: 4px; margin-top: 36px; }}
 table {{ border-collapse: collapse; width: 100%; margin: 12px 0; font-size: 13px; }}
 th, td {{ border-bottom: 1px solid #e5e5e5; padding: 6px 8px; text-align: left; }} th {{ background: #f6f6f6; }}
 .wide {{ overflow-x: auto; }} .meta {{ color: #666; font-size: 12px; }}
 .ok {{ border-left: 4px solid #008a17; padding-left: 10px; }} .warn {{ border-left: 4px solid #ec4647; padding-left: 10px; }}
 figure {{ margin: 16px 0; }} figcaption {{ font-weight: 600; margin-bottom: 4px; }} svg text {{ font-size: 13px; fill: #191919; }}
</style></head><body>
<h1>ReCore evaluation report</h1>
<p class="meta">Generated {datetime.now():%Y-%m-%d %H:%M}. Measured on VirtualBox VMs.</p>
<h2>System and method</h2>
<p>A Windows host schedules jobs for eight Ubuntu User VMs through a Root VM. Both schedulers share a budget of {BUDGET} cores,
and each VM's online CPUs are changed with VirtualBox hot-plug. Jobs are submitted from inside the VMs at fixed times, so
every scheduler receives the same workload. Each job trains a small neural network in pure Python.</p>
{_table(["Scheduler", "Rules"], [[p, POLICY_RULES[p]] for p in used])}
{"".join(_section(run, results) for run, results in runs)}
<h2>Limitations</h2>
<ul>
 <li>Each result is a single run; repeat runs are needed before quoting averages.</li>
 <li>This evaluation covers one situation: jobs that ask for 2 cores and use 1. In other tests, where jobs used every core they asked for and all users were busy, ReCore was slower than FIFO.</li>
 <li>ReCore can promise more cores than the budget, relying on jobs not suddenly using all they asked for. No sudden spikes were tested.</li>
 <li>The training job is a stand-in for ML workloads, not a deep-learning framework.</li>
 <li>The host has 64 hardware threads, so contention beyond the {BUDGET}-core budget may not appear.</li>
 <li>ReCore needs about 15 seconds of reports before it trusts a job's measured usage.</li>
</ul>
</body></html>"""
