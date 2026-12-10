"""
Run on the Windows host: execute a scenario under FIFO and ReCore on the
real VMs and save the results in results/runs/<run>/.

    myenv312\\Scripts\\python.exe -m scripts.run_experiment overask-all

The Streamlit app starts this as a background process. All VMs and the Root
service must be running. VM passwords are read by VBoxManage from
%USERPROFILE%\\recore-secrets\\userN.txt. The server is restarted for every
scheduler and left running ReCore at the end.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psutil
import requests

from metrics.compute import summarize
from metrics.scenarios import BUDGET, POLICIES, SCENARIOS

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "results" / "runs"
VBOX = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
SECRETS = Path.home() / "recore-secrets"
SERVER = "http://192.168.56.1:8000"
VMS = range(1, 9)
LOG = "/tmp/recore-demo.log"
RUN_LIMIT = 1200
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Cancelled(Exception):
    pass


def guest(n: int, script: str):
    """
    Run a short command in a VM.

    An open guestcontrol session keeps a helper busy inside the VM (about
    half a CPU or more), so long-running programs must be detached.
    """

    command = [
        VBOX, "guestcontrol", f"User{n}", "run", "--username", f"user{n}",
        "--passwordfile", str(SECRETS / f"user{n}.txt"), "--exe", "/bin/sh",
        "--wait-stdout", "--wait-stderr", "--", "-c", script,
    ]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=90, creationflags=NO_WINDOW)


def start_detached(n: int, program: str):
    """Start a program in a VM, append its output to the log, and disconnect."""

    guest(n, f"cd /mnt/recore && PYTHONDONTWRITEBYTECODE=1 setsid nohup {program} >> {LOG} 2>&1 < /dev/null &")


def stop_server():
    for process in psutil.process_iter(["name", "cmdline"]):
        line = " ".join(process.info["cmdline"] or [])
        if "-m server.main" in line or "ReCore server" in line:
            try:
                process.kill()
            except psutil.Error:
                pass
    time.sleep(2)


def start_server(policy: str):
    scheduler, reserve, cores, extra = POLICIES[policy]
    stop_server()
    command = [sys.executable, "-m", "server.main", "--scheduler", scheduler,
               "--host-cores", str(BUDGET), "--reserve-cores", str(reserve), "--host", "0.0.0.0", "--port", "8000", *extra]
    for n in VMS:
        command += ["--vm", f"User{n}:{cores}"]
    subprocess.Popen(command, cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE)

    for _ in range(60):
        try:
            requests.get(f"{SERVER}/health", timeout=2).raise_for_status()
            return
        except requests.RequestException:
            time.sleep(0.5)
    raise RuntimeError("The server did not start.")


def get(path):
    return requests.get(SERVER + path, timeout=60).json()


def stop_agents():
    for n in VMS:
        guest(n, 'pkill -TERM -f "[n]odes.user.agent"; pkill -f "[s]cripts.workload_client"; true')


class Run:
    """Progress and results of one run, written to its folder for the GUI."""

    def __init__(self, folder: Path, scenario: str, policies: list[str]):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.meta = {
            "scenario": scenario,
            "policies": policies,
            "state": "running",
            "pid": os.getpid(),
            "started": datetime.now().isoformat(timespec="seconds"),
            "finished": None,
            "progress": 0.0,
            "message": "Starting",
        }
        self.save()

    def save(self):
        temporary = self.folder / "meta.tmp"
        temporary.write_text(json.dumps(self.meta, indent=2), encoding="utf-8")
        temporary.replace(self.folder / "meta.json")

    def update(self, message: str, progress: float | None = None):
        if (self.folder / "cancel").exists() and self.meta["state"] == "running":
            raise Cancelled()
        self.meta["message"] = message
        if progress is not None:
            self.meta["progress"] = round(min(progress, 1.0), 3)
        self.save()
        print(message, flush=True)


def wait_until_idle(run: Run):
    """All agents heard from, and every VM scaled down to one vCPU."""

    deadline = time.time() + 150
    while time.time() < deadline:
        vms = get("/resources")["vms"]
        reports = get("/resources/reports")
        if all(v["online"] for v in vms.values()) and len(reports) == 8 \
                and all(r["total_vcpus"] == 1 for r in reports.values()):
            time.sleep(8)
            return
        run.update(run.meta["message"])
        time.sleep(2)
    raise RuntimeError("The VMs did not settle at one CPU. Check that all eight are running.")


def run_policy(run: Run, policy: str, index: int):
    scenario = run.meta["scenario"]
    workload = json.loads((ROOT / "config" / "workloads" / f"{scenario}.json").read_text(encoding="utf-8"))
    run_id = f"{policy.lower().replace('+', '-')}-{scenario}"
    share = 1 / len(run.meta["policies"])
    at = lambda fraction: (index + fraction) * share

    run.update(f"{policy}: restarting the server", at(0.02))
    stop_agents()
    start_server(policy)

    run.update(f"{policy}: starting an agent in each VM", at(0.05))
    for n in VMS:
        guest(n, f": > {LOG}; echo '===== {policy} scheduler, scenario {scenario} =====' >> {LOG}")
        start_detached(n, f"timeout {RUN_LIMIT + 150} python3 -u -m nodes.user.agent --vm-id User{n}")

    run.update(f"{policy}: waiting for idle VMs to scale down to 1 CPU", at(0.1))
    wait_until_idle(run)

    start_at = time.time() + 12
    run.update(f"{policy}: each VM is loading its jobs", at(0.15))
    for n in VMS:
        start_detached(n, f"python3 -u -m scripts.workload_client --vm-id User{n} "
                          f"--workload config/workloads/{scenario}.json --run-id {run_id} --start-at {start_at}")

    total = len(workload["jobs"])
    last_arrival = start_at + max(job["offset"] for job in workload["jobs"]) + 10
    peak_loans = peak_promised = 0

    while time.time() < start_at + RUN_LIMIT:
        time.sleep(3)
        jobs = get("/jobs")
        resources = get("/resources")
        peak_loans = max(peak_loans, resources["lending"]["active_loan_count"])
        peak_promised = max(peak_promised, sum(v["reserved_job_cores"] for v in resources["vms"].values()))
        finished = sum(j["status"] in ("completed", "failed") for j in jobs)
        run.update(f"{policy}: {finished} of {total} jobs finished", at(0.18 + 0.77 * finished / total))
        if time.time() > last_arrival and all(j["status"] in ("completed", "failed") for j in jobs):
            break

    jobs = get("/jobs")
    leftover = get("/resources")["lending"]["active_loan_count"]

    run.update(f"{policy}: collecting each VM's terminal log", at(0.96))
    stop_agents()
    logs = run.folder / "logs" / run_id.rsplit(f"-{scenario}", 1)[0]
    logs.mkdir(parents=True, exist_ok=True)
    for n in VMS:
        (logs / f"User{n}.log").write_text(guest(n, f"cat {LOG}").stdout, encoding="utf-8")

    summary = summarize(workload["jobs"], jobs)
    summary["peak cores promised"] = peak_promised
    summary["peak active loans"] = peak_loans
    summary["loans left over"] = leftover

    (run.folder / f"{policy}.json").write_text(
        json.dumps({"summary": summary, "jobs": jobs}, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Compare schedulers on the real VMs")
    parser.add_argument("scenario", choices=list(SCENARIOS))
    parser.add_argument("--show-vms", action="store_true",
                        help="Open a live terminal in each VM and arrange the windows")
    parser.add_argument("--run-dir", help="Folder for the results (default: a new one under results/runs)")
    args = parser.parse_args()

    policies = list(POLICIES)
    folder = Path(args.run_dir) if args.run_dir else RUNS / f"{datetime.now():%Y%m%d-%H%M%S}-{args.scenario}"
    run = Run(folder, args.scenario, policies)

    try:
        if args.show_vms:
            from gui import screen

            run.update("Opening a terminal in each VM and arranging the windows", 0.0)
            views = screen.open_vm_views()
            run.meta["demo"] = True
            run.meta["not_logged_in"] = [vm for vm, answer in views.items() if answer == "NOLOGIN"]
            screen.arrange_windows()

        for index, policy in enumerate(policies):
            run_policy(run, policy, index)
        run.meta.update(state="completed", progress=1.0, message="Finished")

    except Cancelled:
        run.meta.update(state="cancelled", message="Cancelled")

    except Exception as exc:
        run.meta.update(state="failed", message=f"{type(exc).__name__}: {exc}")
        raise

    finally:
        run.meta["finished"] = datetime.now().isoformat(timespec="seconds")
        run.save()
        stop_agents()
        start_server("ReCore")


if __name__ == "__main__":
    main()
