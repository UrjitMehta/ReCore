"""
Core map: every core as a box under its user.

    red    - a core held by a job (labelled with the job, and the lender if borrowed)
    green  - a free core
    yellow - a job waiting for cores

Every box also carries text, so colour is never the only signal.
The same picture is built from live server data or replayed from a finished run.
"""

from html import escape

from metrics.compute import job_rows
from metrics.scenarios import POLICIES

USERS = [f"User{n}" for n in range(1, 9)]

# scheduler -> (cores each user owns, reserve cores)
LAYOUT = {name: (per_user, reserve) for name, (_, reserve, per_user, _) in POLICIES.items()}

STYLE = """<style>
.cm { font-family: "Source Sans Pro", "Segoe UI", sans-serif; font-size: 13px; }
.cm-row { display: grid; grid-template-columns: 62px minmax(0, 1fr); column-gap: 8px; align-items: center;
          padding: 6px 0; border-bottom: 1px solid rgba(128,128,128,.22); }
.cm-name { font-weight: 700; } .cm-name small { display: block; font-weight: 400; opacity: .7; font-size: 11px; }
.cm-boxes { display: flex; flex-wrap: wrap; gap: 5px; }
.cm-box { width: 62px; height: 38px; border-radius: 6px; display: flex; flex-direction: column; justify-content: center;
          align-items: center; line-height: 1.15; font-size: 11px; text-align: center; overflow: hidden; }
.cm-box b { font-size: 12px; } .cm-box { font-size: 10px; }
.cm-busy { background: #c0362c; color: #fff; }
.cm-borrowed { background: #c0362c; color: #fff; border: 3px dashed #ffd8d4; box-sizing: border-box; }
.cm-free { background: #1f7a34; color: #fff; }
.cm-wait { background: #f5c518; color: #1d1d1d; }
.cm-note { grid-column: 2; font-size: 11px; opacity: .8; }
.cm-legend { display: flex; flex-wrap: wrap; gap: 16px; margin: 2px 0 8px; align-items: center; }
.cm-key { display: inline-block; width: 14px; height: 14px; border-radius: 3px; vertical-align: -2px; margin-right: 5px; }
.cm-title { font-weight: 700; font-size: 15px; margin: 4px 0; }
</style>"""

LEGEND = """<div class="cm-legend">
<span><i class="cm-key" style="background:#c0362c"></i>core in use</span>
<span><i class="cm-key" style="background:#c0362c;border:2px dashed #ffd8d4;box-sizing:border-box"></i>borrowed or reused core (dashed)</span>
<span><i class="cm-key" style="background:#1f7a34"></i>free core</span>
<span><i class="cm-key" style="background:#f5c518"></i>waiting job</span>
</div>"""


def short(job_id: str) -> str:
    """'recore-overask-all-User1-j2' -> 'j2'."""

    return job_id.rsplit("-", 1)[-1]


def _box(kind: str, title: str, detail: str = "") -> str:
    return f'<div class="cm-box cm-{kind}"><b>{escape(title)}</b>{escape(detail)}</div>'


def _row(name: str, sub: str, boxes: list[str], notes: str) -> str:
    return (f'<div class="cm-row"><div class="cm-name">{escape(name)}<small>{escape(sub)}</small></div>'
            f'<div class="cm-boxes">{"".join(boxes)}</div><div class="cm-note">{escape(notes)}</div></div>')


def render(state: dict, title: str = "") -> str:
    """
    state = {
      "users": {name: {"jobs": [{"job", "own", "borrowed": [(lender, cores)], "label"}],
                       "free": int, "lent": {borrower: cores}, "waiting": [(job, cores)], "online": bool}},
      "reserve": {"total": int, "used": {lender: cores}},
    }
    """

    rows = []
    for name, user in state["users"].items():
        boxes = []
        for job in user["jobs"]:
            boxes += [_box("busy", job["job"], job.get("label", "own core")) for _ in range(job["own"])]
            boxes += [_box("borrowed", job["job"], "reused idle") for _ in range(job.get("reused", 0))]
            for lender, cores in job["borrowed"]:
                boxes += [_box("borrowed", job["job"], f"from {lender}") for _ in range(cores)]
        boxes += [_box("free", "free") for _ in range(user["free"])]
        boxes += [_box("wait", job, f"waiting · {cores}") for job, cores in user["waiting"]]

        notes = ", ".join(f"lent {cores} to {borrower}" for borrower, cores in user["lent"].items())
        rows.append(_row(name, "" if user.get("online", True) else "offline", boxes, notes))

    reserve = state["reserve"]
    if reserve["total"]:
        boxes = []
        for lender, cores in reserve["used"].items():
            boxes += [_box("busy", "reserve", f"backs {lender}") for _ in range(cores)]
        boxes += [_box("free", "free") for _ in range(reserve["total"] - sum(reserve["used"].values()))]
        rows.append(_row("Reserve", f"{reserve['total']} cores", boxes, ""))

    heading = f'<div class="cm-title">{escape(title)}</div>' if title else ""
    return f'{STYLE}<div class="cm">{heading}{"".join(rows)}</div>'


def _empty_users() -> dict:
    return {name: {"jobs": [], "free": 0, "lent": {}, "waiting": [], "online": True} for name in USERS}


def from_live(resources: dict, jobs: list[dict]) -> dict:
    """Build the picture from the server's /resources and /jobs."""

    users = _empty_users()
    loans = resources["lending"]["active_loans"]
    vms = resources["vms"]

    for loan in loans:
        lent = users[loan["lender"]]["lent"]
        lent[loan["borrower"]] = lent.get(loan["borrower"], 0) + loan["cores"]

    for job in jobs:
        user = users.get(job["user_vm_id"])
        if user is None:
            continue

        if job["status"] == "queued":
            user["waiting"].append((short(job["job_id"]), job["requested_vcpus"]))

        elif job["status"] in ("allocated", "running"):
            allocation = job["allocation"]
            mine = set(allocation.get("loan_ids", []))
            user["jobs"].append({
                "job": short(job["job_id"]),
                "own": allocation.get("existing_cores", job["requested_vcpus"]),
                "reused": allocation.get("direct_cores", 0),
                "borrowed": [(loan["lender"], loan["cores"]) for loan in loans if loan["loan_id"] in mine],
                "label": "starting" if job["status"] == "allocated" else "own core",
            })

    used = {}
    for loan in loans:
        if loan["reserve_backed"]:
            used[loan["lender"]] = used.get(loan["lender"], 0) + loan["cores"]

    for name, user in users.items():
        vm = vms.get(name, {})
        user["online"] = vm.get("online", False)
        user["free"] = max(0, vm.get("total_capacity", 0) - vm.get("reserved_job_cores", 0))

    return {"users": users, "reserve": {"total": resources["reserve_pool"]["total_cores"], "used": used}}


def at_time(policy: str, records: list[dict], seconds: float) -> dict:
    """Rebuild the picture at a moment of a finished run, from its job records."""

    per_user, reserve_total = LAYOUT[policy]
    users = _empty_users()
    used = {}
    rows = {row["job"]: row for row in job_rows(records)}

    for record in records:
        key = "User" + record["job_id"].split("-User", 1)[1]
        row = rows[key]
        user = users[record["user_vm_id"]]
        cores = record["requested_vcpus"]

        if row["started (s)"] is not None and row["started (s)"] <= seconds < (row["finished (s)"] or 1e12):
            allocation = record["allocation"]
            own = allocation.get("existing_cores", cores)
            borrowed = [(loan["lender"], loan["cores"]) for loan in allocation.get("loans", [])]
            for lender, amount in borrowed:
                used[lender] = used.get(lender, 0) + amount
                lent = users[lender]["lent"]
                lent[record["user_vm_id"]] = lent.get(record["user_vm_id"], 0) + amount
            user["jobs"].append({"job": short(record["job_id"]), "own": own, "borrowed": borrowed,
                                 "reused": allocation.get("direct_cores", 0)})

        elif row["queued (s)"] <= seconds and (row["started (s)"] is None or seconds < row["started (s)"]):
            user["waiting"].append((short(record["job_id"]), cores))

    for user in users.values():
        user["free"] = max(0, per_user - sum(job["own"] for job in user["jobs"]))

    return {"users": users, "reserve": {"total": reserve_total, "used": used}}


def counts(state: dict) -> tuple[int, int]:
    """(cores held by jobs, jobs waiting)"""

    busy = sum(job["own"] + job.get("reused", 0) + sum(c for _, c in job["borrowed"])
               for user in state["users"].values() for job in user["jobs"])
    return busy, sum(len(user["waiting"]) for user in state["users"].values())
