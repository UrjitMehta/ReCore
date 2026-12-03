"""
Everything the Streamlit app does to the system. The UI only calls these.
"""

import base64
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import psutil
import requests

from metrics.scenarios import POLICIES, SCENARIOS
from scripts.run_experiment import (LOG, NO_WINDOW, ROOT, RUNS, SECRETS, SERVER, VBOX, VMS, guest,
                                    start_detached, start_server, stop_agents)

ROOT_URL = "http://192.168.56.111:8001"
ALL_VMS = ["Root"] + [f"User{n}" for n in VMS]


def _get(url, timeout=3):
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError):
        return None


def running_vms() -> set[str]:
    result = subprocess.run([VBOX, "list", "runningvms"], capture_output=True, text=True,
                            timeout=30, creationflags=NO_WINDOW)
    return {line.split('"')[1] for line in result.stdout.splitlines() if line.startswith('"')}


def status() -> dict:
    """Readiness checks. None of these open a session inside a VM."""

    return {
        "vms": running_vms(),
        "root": _get(f"{ROOT_URL}/health") is not None,
        "server": _get(f"{SERVER}/health"),
        "missing_passwords": [name for name in ["rootvm"] + [f"user{n}" for n in VMS]
                              if not (SECRETS / f"{name}.txt").exists()],
    }


def live() -> dict | None:
    """Current resources, jobs and reports from the server."""

    resources = _get(f"{SERVER}/resources")
    if resources is None:
        return None
    return {
        "resources": resources,
        "jobs": _get(f"{SERVER}/jobs") or [],
        "reports": _get(f"{SERVER}/resources/reports") or {},
    }


def traffic() -> dict:
    """Request records kept by the Root VM and the server (read over HTTP)."""

    return {"root": _get(f"{ROOT_URL}/traffic"), "server": _get(f"{SERVER}/traffic")}


def start_vms() -> list[str]:
    started = []
    for name in ALL_VMS:
        if name not in running_vms():
            subprocess.run([VBOX, "startvm", name, "--type", "gui"], capture_output=True,
                           timeout=180, creationflags=NO_WINDOW)
            started.append(name)
    return started


def start_root_service() -> str:
    script = (
        'if pgrep -f "[n]odes.root.root_node" >/dev/null; then echo "already running"; else '
        "cd /mnt/recore && PYTHONDONTWRITEBYTECODE=1 setsid nohup /home/rootvm/recore-root-venv/bin/python "
        "-m nodes.root.root_node --server-url http://192.168.56.1:8000 --host 0.0.0.0 --port 8001 "
        "> /home/rootvm/recore-root.log 2>&1 < /dev/null & sleep 3; echo started; fi"
    )
    encoded = base64.b64encode(script.encode()).decode()
    result = subprocess.run(
        [VBOX, "guestcontrol", "Root", "run", "--username", "rootvm", "--passwordfile",
         str(SECRETS / "rootvm.txt"), "--exe", "/bin/sh", "--wait-stdout", "--wait-stderr",
         "--", "-c", f"echo {encoded} | base64 -d | sh"],
        capture_output=True, text=True, timeout=90, creationflags=NO_WINDOW)
    return (result.stdout or result.stderr).strip()


# ---------------------------------------------------------------- experiments

def list_runs() -> list[dict]:
    """All runs, newest first."""

    runs = []
    for folder in RUNS.glob("*"):
        meta_file = folder / "meta.json"
        if not meta_file.exists():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        # Runs of the earlier 16-core scenarios stay on disk but are not shown.
        if meta.get("scenario") not in SCENARIOS:
            continue
        meta["id"] = folder.name
        meta["folder"] = folder
        if meta["state"] == "running" and not _runner_alive(meta.get("pid")):
            meta["state"] = "interrupted"
        runs.append(meta)
    return sorted(runs, key=lambda m: m.get("started") or "", reverse=True)


def _runner_alive(pid) -> bool:
    try:
        return pid is not None and "run_experiment" in " ".join(psutil.Process(pid).cmdline())
    except psutil.Error:
        return False


def active_run() -> dict | None:
    return next((r for r in list_runs() if r["state"] == "running"), None)


def results_of(run: dict) -> dict:
    """{policy: {"summary", "jobs"}} for the policies that have finished."""

    found = {}
    for policy in POLICIES:
        file = run["folder"] / f"{policy}.json"
        if file.exists():
            found[policy] = json.loads(file.read_text(encoding="utf-8"))
    return found


def log_of(run: dict, policy: str, vm: str) -> str:
    folder = policy.lower().replace("+", "-")
    file = run["folder"] / "logs" / folder / f"{vm}.log"
    return file.read_text(encoding="utf-8") if file.exists() else ""


def start_experiment(scenario: str, show_vms: bool = False) -> str:
    if active_run():
        raise RuntimeError("An experiment is already running.")

    folder = RUNS / f"{datetime.now():%Y%m%d-%H%M%S}-{scenario}"
    folder.mkdir(parents=True)
    command = [sys.executable, "-u", "-m", "scripts.run_experiment", scenario, "--run-dir", str(folder)]
    if show_vms:
        command.append("--show-vms")

    with open(folder / "runner.log", "w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)

    # Visible at once, so a second click cannot start a second run.
    (folder / "meta.json").write_text(json.dumps({
        "scenario": scenario, "policies": [], "state": "running", "pid": process.pid,
        "started": datetime.now().isoformat(timespec="seconds"), "progress": 0.0, "message": "Starting",
    }), encoding="utf-8")
    return folder.name


def cancel_experiment(run: dict):
    (run["folder"] / "cancel").write_text("cancel", encoding="utf-8")


# ---------------------------------------------------------------- manual control

def start_agents(scheduler: str):
    """Restart the server and run an agent in every User VM."""

    stop_agents()
    start_server(scheduler)
    for n in VMS:
        guest(n, f": > {LOG}")
        start_detached(n, f"python3 -u -m nodes.user.agent --vm-id User{n}")


def stop_all_agents():
    stop_agents()


def submit_training_job(n: int, cores: int, uses: int, epochs: int) -> str:
    """Submit one training job from inside the VM. Only numbers reach the shell."""

    n, cores, uses, epochs = int(n), int(cores), int(uses), int(epochs)
    result = guest(n, "cd /mnt/recore && python3 -B -m scripts.submit_job "
                      f"--vm-id User{n} --vcpus {cores} 'python3 -B -m scripts.train {uses} {epochs}' 2>&1 | tail -1")
    return result.stdout.strip() or result.stderr.strip()


def vm_terminal(n: int, lines: int = 40) -> str:
    return guest(int(n), f"tail -n {int(lines)} {LOG} 2>/dev/null").stdout
