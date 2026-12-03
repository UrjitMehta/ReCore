"""
Three-level picture of the system: Windows server - Root VM - User VMs.

All figures come from the server and from the Root VM's own request record.
"""

from datetime import datetime
from html import escape

from gui.coremap import short

USERS = [f"User{n}" for n in range(1, 9)]
ACTIVE_SECONDS = 6
OFFLINE_SECONDS = 15

REQUEST_NAMES = {
    "/jobs/submit": "submit a job",
    "/jobs/allocation": "ask for my job",
    "/jobs/status": "report job status",
    "/resources/report": "report CPU usage",
    "/heartbeat": "heartbeat",
}

STYLE = """<style>
.tp { font-family: "Source Sans Pro", "Segoe UI", sans-serif; font-size: 13px; text-align: center; }
.tp-box { border: 2px solid #257de0; border-radius: 10px; padding: 8px 14px; margin: 0 auto; max-width: 560px; }
.tp-box b { font-size: 15px; display: block; }
.tp-root { border-color: #7a5bd6; }
.tp-link { display: flex; flex-direction: column; align-items: center; padding: 3px 0; }
.tp-link i { width: 3px; height: 18px; background: rgba(128,128,128,.55); display: block; }
.tp-link.on i { background: #f2a600; }
.tp-link span { font-size: 12px; opacity: .85; }
.tp-bus { height: 3px; background: rgba(128,128,128,.55); margin: 0 6%; }
.tp-users { display: grid; grid-template-columns: repeat(8, minmax(0, 1fr)); gap: 6px; }
.tp-user { border: 2px solid rgba(128,128,128,.45); border-radius: 8px; padding: 6px 4px; margin-top: 12px;
           position: relative; line-height: 1.35; font-size: 11.5px; overflow: hidden; }
.tp-user b { font-size: 13px; display: block; }
.tp-user.on { border-color: #f2a600; box-shadow: 0 0 0 2px rgba(242,166,0,.35); }
.tp-user.off { opacity: .45; }
.tp-tag { display: block; border-radius: 4px; margin-top: 3px; padding: 0 2px; }
.tp-run { background: #c0362c; color: #fff; } .tp-wait { background: #f5c518; color: #1d1d1d; }
.tp-free { background: #1f7a34; color: #fff; }
.tp-note { font-size: 12px; opacity: .8; margin-top: 8px; }
@media (max-width: 800px) { .tp-users { grid-template-columns: repeat(4, minmax(0, 1fr)); } }
</style>"""


def render(data: dict | None, traffic: dict) -> str:
    """data: backend.live() (None while the server restarts); traffic: backend.traffic()."""

    root = traffic.get("root") or {}
    senders = root.get("senders", {})
    now = root.get("now", 0)

    jobs = data["jobs"] if data else []
    reports = data["reports"] if data else {}

    cards, busy_link = [], False
    for name in USERS:
        sender = senders.get(name, {})
        online = bool(sender) and now - sender["last_seen"] <= OFFLINE_SECONDS
        active = bool(sender) and now - sender["last_action"] <= ACTIVE_SECONDS
        busy_link |= active
        running = [short(j["job_id"]) for j in jobs if j["user_vm_id"] == name and j["status"] in ("allocated", "running")]
        waiting = [short(j["job_id"]) for j in jobs if j["user_vm_id"] == name and j["status"] == "queued"]
        cpus = reports.get(name, {}).get("total_vcpus")
        tags = ""
        if running:
            tags += f'<span class="tp-tag tp-run">running {escape(", ".join(running))}</span>'
        if waiting:
            tags += f'<span class="tp-tag tp-wait">waiting {escape(", ".join(waiting))}</span>'
        if online and not running and not waiting:
            tags += '<span class="tp-tag tp-free">idle</span>'

        cards.append(
            f'<div class="tp-user {"on" if active else ""} {"" if online else "off"}"><b>{name}</b>'
            f'{escape(sender.get("ip", "no requests yet"))}<br>'
            f'{"online" if online else "not heard from"}<br>'
            f'{cpus if cpus is not None else "?"} CPU(s) online{tags}</div>')


    if data:
        resources = data["resources"]
        counted = {state: sum(j["status"] == state for j in jobs) for state in ("running", "queued", "completed")}
        server_line = (f'{counted["running"]} running · {counted["queued"]} waiting · {counted["completed"]} completed · '
                       f'{resources["lending"]["active_loan_count"]} loans')
    else:
        server_line = "restarting or stopped"

    link = "on" if busy_link else ""
    return f"""{STYLE}<div class="tp">
<div class="tp-box"><b>Level 1 · Windows host: ReCore server</b>192.168.56.1:8000 · decides who gets which cores<br>
{escape(server_line)}</div>
<div class="tp-link {link}"><i></i><span>▲ requests forwarded &nbsp; ▼ replies returned</span><i></i></div>
<div class="tp-box tp-root"><b>Level 2 · Root VM: forwarder</b>192.168.56.111:8001 · checks each message and passes it on; decides nothing{"" if root else "<br>NOT REACHABLE"}</div>
<div class="tp-link {link}"><i></i></div><div class="tp-bus"></div>
<div class="tp-users">{"".join(cards)}</div>
<div class="tp-note"><b>Level 3 · User VMs.</b> A User VM always starts the conversation; the server never calls it.
An orange outline means that VM sent a job request or status in the last {ACTIVE_SECONDS} seconds.<br>
Adding or removing vCPUs is separate: the server asks VirtualBox directly, not through Root.</div></div>"""


def request_log(traffic: dict, limit: int = 15) -> list[dict]:
    """Newest first: what each User VM sent through Root and the answer it got."""

    root = traffic.get("root") or {}
    rows = []
    for event in reversed(root.get("events", [])[-limit:]):
        rows.append({
            "time": datetime.fromtimestamp(event["time"]).strftime("%H:%M:%S"),
            "from": f'{event["from"]} ({event["ip"]})',
            "path": "User VM → Root → server",
            "request": REQUEST_NAMES.get(event["endpoint"], event["endpoint"]),
            "job": event.get("job_id") or "",
            "answer": event["answer"],
            "round trip (ms)": event["ms"],
        })
    return rows
