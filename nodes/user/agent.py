"""
agent.py

Long-running User VM agent for ReCore.

Heartbeats are sent from their own thread, so the VM stays online
while the main loop waits for a CPU resize.

Each cycle the agent:
    1. Reports finished jobs.
    2. Sends a resource report.
    3. Collects and starts any waiting allocations.

Jobs run concurrently; the agent must stay alive until they finish.

Run inside a User VM:

    python3 -B -m nodes.user.agent --vm-id User2 --root-url http://192.168.56.111:8001
"""

import argparse
import logging
import signal
import threading
import time

from common.models import JobStatus
from common.protocol import MessageType
from nodes.user.client import UserVMClient

log = logging.getLogger("recore.agent")


class UserVMAgent:
    """Drive the job lifecycle for one User VM."""

    def __init__(self, client: UserVMClient, interval: float = 3.0, max_report_attempts: int = 60,
                 heartbeat_client: UserVMClient | None = None):
        self.client = client
        # A separate client, because the two threads must not share a session.
        self.heartbeat_client = heartbeat_client or client
        self._stop_heartbeats = threading.Event()
        self.interval = interval
        self.max_report_attempts = max_report_attempts

        # job_id -> {"running_reported": bool, "attempts": int}
        self._active: dict[str, dict] = {}

    def run(self) -> None:
        """Run until interrupted, then fail any unfinished jobs."""

        log.info("Agent started for %s", self.client.vm_id)

        heartbeats = threading.Thread(target=self._send_heartbeats, name="Heartbeat", daemon=True)
        heartbeats.start()

        try:
            while True:
                self.run_once()
                time.sleep(self.interval)

        except KeyboardInterrupt:
            log.info("Stopping")

        finally:
            self.shutdown()
            self._stop_heartbeats.set()
            heartbeats.join(timeout=5)

    def _send_heartbeats(self) -> None:
        while not self._stop_heartbeats.is_set():
            self._attempt("heartbeat", self.heartbeat_client.send_heartbeat)
            self._stop_heartbeats.wait(self.interval)

    def run_once(self) -> None:
        """Perform one agent cycle. Communication errors are retried next cycle."""

        # Finished jobs go first so their resources are free before polling.
        self._report_finished_jobs()
        self._attempt("resource report", self.client.report_resources)
        self._collect_allocations()

    def shutdown(self) -> None:
        """Terminate unfinished jobs and report them."""

        for job_id in list(self._active):
            if self.client.executor.get_job(job_id).status == JobStatus.RUNNING:
                self._attempt(f"terminate {job_id}", lambda: self.client.executor.terminate_job(job_id))

        self._report_finished_jobs()

    def _collect_allocations(self) -> None:
        while True:
            response = self._attempt("allocation request", self.client.request_allocation)

            # The server is changing this VM's CPUs: report again shortly.
            if response and response.get("status") == "resizing":
                time.sleep(1.0)
                continue

            if not response or response.get("status") != "allocated":
                return

            self._start_job(response)

    def _start_job(self, allocation: dict) -> None:
        job_id = allocation["job"]["job_id"]

        try:
            self.client.execute_allocation(allocation)
            self._active[job_id] = {"running_reported": True, "attempts": 0}
            log.info("Started %s with %s online vCPUs", job_id, allocation.get("expected_online_vcpus"))

        except Exception as exc:
            log.error("Could not start %s: %s", job_id, exc)

            try:
                self.client.executor.get_job(job_id)
            except KeyError:
                # The process never started: release the allocation.
                self._attempt(f"failure report for {job_id}", lambda: self._report_start_failure(job_id, exc))
            else:
                # The process is running but the server was not told.
                self._active[job_id] = {"running_reported": False, "attempts": 0}

    def _report_start_failure(self, job_id: str, error: Exception) -> None:
        self.client._send(
            "status",
            MessageType.JOB_FAILED,
            {"job_id": job_id, "vm_id": self.client.vm_id, "status": "failed", "error": str(error)},
        )

    def _report_finished_jobs(self) -> None:
        for job_id, state in list(self._active.items()):
            record = self.client.executor.get_job(job_id)

            if record.status == JobStatus.RUNNING:
                continue

            try:
                if not state["running_reported"]:
                    self.client.report_job_status(job_id, status="running")
                    state["running_reported"] = True

                self.client.report_finished_job(job_id)

            except Exception as exc:
                state["attempts"] += 1
                log.warning("Could not report %s (attempt %d): %s", job_id, state["attempts"], exc)

                if state["attempts"] >= self.max_report_attempts:
                    log.error("Giving up on %s; the server may still hold its resources", job_id)
                    del self._active[job_id]

                continue

            log.info("Reported %s as %s (return code %s)", job_id, record.status.value, record.return_code)

            output = record.stdout.strip().splitlines()
            if output:
                log.info("Output of %s: %s", job_id, output[-1])
            del self._active[job_id]

    @staticmethod
    def _attempt(description: str, action):
        try:
            return action()
        except Exception as exc:
            log.warning("%s failed: %s", description, exc)
            return None


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description="ReCore User VM agent")
    parser.add_argument("--vm-id", required=True, help="Registered VM name, e.g. User2")
    parser.add_argument("--root-url", default="http://192.168.56.111:8001", help="Root VM base URL")
    parser.add_argument("--interval", type=float, default=3.0, help="Seconds between cycles")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _interrupt)

    with UserVMClient(vm_id=args.vm_id, root_url=args.root_url, timeout=60) as client,             UserVMClient(vm_id=args.vm_id, root_url=args.root_url, timeout=10) as heartbeat_client:
        UserVMAgent(client, interval=args.interval, heartbeat_client=heartbeat_client).run()


if __name__ == "__main__":
    main()
