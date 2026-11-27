
"""
main.py

Central Windows Server for ReCore.

Responsibilities:
    - Host the FastAPI communication interface.
    - Select FIFO or ReCore at startup.
    - Accept User VM job submissions.
    - Coordinate scheduling through JobManager.
    - Deliver allocations to the correct User VM.
    - Receive execution status and resource reports.
    - Release resources and reconsider waiting jobs.

The Windows Server owns ResourceManager and the reserve pool.
"""

import argparse
import math
import threading

from collections import deque
from dataclasses import asdict
from typing import Any

import psutil
import uvicorn

from fastapi import FastAPI, HTTPException
from server.virtualbox_manager import VirtualBoxManager

from common.models import (JobRequest, VMResourceReport)
from common.protocol import Message, MessageType, ProtocolError

from server.job_manager import JobManager
from server.resources.resource_manager import ResourceManager
from server.scheduler.fifo import FIFOScheduler
from server.scheduler.recore import ReCoreScheduler


class ReCoreServer:
    """Central coordination layer for the Windows Server."""

    def __init__(self, scheduler_name: str, resource_manager: ResourceManager):
        scheduler_name = scheduler_name.upper()

        self.resource_manager = resource_manager
                # Windows-host controller for runtime VirtualBox CPU changes.
        self.virtualbox_manager = VirtualBoxManager()

        # Last CPU IDs reported or reconciled for each User VM.
        self._online_cpu_ids: dict[str, list[int]] = {}

        if scheduler_name == "FIFO":
            self.scheduler = FIFOScheduler()

        elif scheduler_name == "RECORE":
            self.scheduler = ReCoreScheduler(resource_manager)

        else:
            raise ValueError(f"Unsupported scheduler: {scheduler_name}")

        self.scheduler_name = scheduler_name
        self.job_manager = JobManager(self.scheduler)

        # Allocated jobs waiting to be collected by their User VMs.
        self._allocation_queues: dict[str, deque] = {}

        # Latest monitoring report received from each VM.
        self._resource_reports: dict[str, dict[str, Any]] = {}

        self._lock = threading.RLock()

    def _schedule_pending(self) -> list:
        """
        Schedule queued jobs and place successful allocations
        into the corresponding User VM allocation queues.
        """

        scheduled = self.job_manager.schedule_pending()

        for record in scheduled:
            request = record.request

            allocation = {"job": asdict(request), "allocation": record.allocation}

            queue = self._allocation_queues.setdefault(request.user_vm_id, deque())

            queue.append(allocation)

        return scheduled

    def _reconcile_vm_vcpus(self, vm_id: str) -> list[int] | None:
        """Reconcile a VM's online vCPUs with its current job reservations."""

        online_cpu_ids = self._online_cpu_ids.get(vm_id)

        if not online_cpu_ids:
            return None

        state = self.resource_manager.get_vm_state(vm_id)
        target_vcpus = max(1, state.reserved_job_cores)

        if target_vcpus > state.total_capacity:
            raise RuntimeError(
                f"Target vCPU count {target_vcpus} exceeds "
                f"{vm_id}'s logical capacity {state.total_capacity}"
            )

        reconciled_cpu_ids = self.virtualbox_manager.set_online_vcpus(
            vm_name=vm_id,
            target_count=target_vcpus,
            online_cpu_ids=online_cpu_ids,
        )

        self._online_cpu_ids[vm_id] = reconciled_cpu_ids

        return reconciled_cpu_ids

    def _decode_message(self, data: dict, expected_type: MessageType) -> Message:
        """Validate an incoming protocol message."""

        try:
            message = Message.from_dict(data)
        except (ProtocolError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid message: {exc}") from exc

        if message.message_type != expected_type:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Expected {expected_type.value}, "
                    f"received {message.message_type.value}"
                ),
            )

        if not isinstance(message.payload, dict):
            raise HTTPException(status_code=400, detail="Message payload must be an object")

        return message

    def submit_job(self, data: dict) -> dict:
        """Accept and schedule a job submission."""

        message = self._decode_message(data, MessageType.JOB_SUBMISSION)

        job_data = message.payload.get("job")

        if not isinstance(job_data, dict):
            raise HTTPException(status_code=400, detail="Missing job object")

        try:
            request = JobRequest(**job_data)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid job request: {exc}") from exc

        if request.user_vm_id != message.sender:
            raise HTTPException(status_code=403, detail="Sender does not own the submitted job")

        try:
            self.resource_manager.get_vm_state(request.user_vm_id)
            record = self.job_manager.submit_job(request)

            with self._lock:
                self._schedule_pending()

        except KeyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        except Exception as exc:
            if isinstance(exc, HTTPException):
                raise

            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {
            "status": "accepted",
            "job_id": record.job_id,
            "job_status": record.status.value,
            "scheduler": self.scheduler_name,
        }

    
    def request_allocation(self, data: dict) -> dict:
        """Return an allocation after reconciling the VM's online CPUs."""

        message = self._decode_message(
            data,
            MessageType.RESOURCE_ALLOCATION_REQUEST,
        )

        vm_id = message.payload.get("vm_id")
        online_cpu_ids = message.payload.get("online_cpu_ids")

        if not vm_id or vm_id != message.sender:
            raise HTTPException(status_code=400, detail="Invalid VM identity")

        if (
            not isinstance(online_cpu_ids, list)
            or not online_cpu_ids
            or any(
                not isinstance(cpu_id, int) or isinstance(cpu_id, bool)
                for cpu_id in online_cpu_ids
            )
        ):
            raise HTTPException(
                status_code=400,
                detail="A valid online_cpu_ids list is required",
            )

        try:
            with self._lock:
                state = self.resource_manager.get_vm_state(vm_id)
                queue = self._allocation_queues.setdefault(vm_id, deque())

                if not queue:
                    self._online_cpu_ids[vm_id] = sorted(set(online_cpu_ids))
                    return {
                        "status": "waiting",
                        "vm_id": vm_id,
                        "job": None,
                    }

                # Peek first. Do not remove the job until CPU
                # reconciliation has completed successfully.
                allocation = queue[0]

                target_vcpus = max(1, state.reserved_job_cores)

                if target_vcpus > state.total_capacity:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Target vCPU count {target_vcpus} exceeds "
                            f"{vm_id}'s logical capacity {state.total_capacity}"
                        ),
                    )

                reconciled_cpu_ids = self.virtualbox_manager.set_online_vcpus(
                    vm_name=vm_id,
                    target_count=target_vcpus,
                    online_cpu_ids=online_cpu_ids,
                )

                # Remove the allocation only after successful reconciliation.
                queue.popleft()

                self._online_cpu_ids[vm_id] = reconciled_cpu_ids

                return {
                    "status": "allocated",
                    "vm_id": vm_id,
                    "expected_online_vcpus": target_vcpus,
                    **allocation,
                }

        except HTTPException:
            raise

        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail=f"CPU reconciliation failed for {vm_id}: {exc}",
            ) from exc


    def update_job_status(self, data: dict) -> dict:
        """Process running, completed, and failed job reports."""

        try:
            message = Message.from_dict(data)
        except (ProtocolError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid message: {exc}") from exc

        payload = message.payload
        job_id = payload.get("job_id")
        vm_id = payload.get("vm_id")

        if not job_id or not vm_id:
            raise HTTPException(status_code=400, detail="job_id and vm_id are required")

        try:
            record = self.job_manager.get_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if record.user_vm_id != message.sender or vm_id != message.sender:
            raise HTTPException(status_code=403, detail="Job status sender does not own this job")

        try:
            with self._lock:

                if message.message_type == MessageType.JOB_STATUS_REQUEST:
                    status = payload.get("status")

                    if status == "running":
                        self.job_manager.mark_running(job_id)

                    else:
                        raise HTTPException(status_code=400, detail=f"Unsupported job status: {status}")

                elif message.message_type == MessageType.JOB_COMPLETED:
                    if payload.get("status") != "completed":
                        raise HTTPException(status_code=400, detail="Invalid completion status")

                    self.job_manager.complete_job(job_id)
                    self._schedule_pending()
                    self._reconcile_vm_vcpus(vm_id)

                elif message.message_type == MessageType.JOB_FAILED:
                    self.job_manager.fail_job(
                        job_id,
                        error=(
                            payload.get("error")
                            or payload.get("stderr")
                            or f"Job exited with code "
                               f"{payload.get('return_code')}"
                        ),
                    )

                    self._schedule_pending()
                    self._reconcile_vm_vcpus(vm_id)

                else:
                    raise HTTPException(status_code=400, detail="Unsupported job status message type")

        except HTTPException:
            raise

        except (KeyError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {
            "status": "accepted",
            "job_id": job_id,
            "job_status": self.job_manager.get_job(job_id).status.value,
        }

    
    def update_resource_report(self, data: dict) -> dict:
        """Receive and process a User VM resource report."""

        message = self._decode_message(data, MessageType.RESOURCE_REPORT)

        report_data = message.payload.get("report")

        if not isinstance(report_data, dict):
            raise HTTPException(status_code=400, detail="Missing resource report")

        try:
            report = VMResourceReport(**report_data)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid resource report: {exc}") from exc

        if report.vm_id != message.sender:
            raise HTTPException(status_code=403, detail="Resource report sender mismatch")

        try:
            with self._lock:
                state = self.resource_manager.get_vm_state(report.vm_id)

                if report.total_vcpus > state.total_capacity:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Reported online vCPUs ({report.total_vcpus}) "
                            f"exceed registered VM capacity "
                            f"({state.total_capacity})"
                        ),
                    )

                used_cores = round(report.total_vcpus * report.cpu_usage_percent / 100)

                self.resource_manager.update_usage(report.vm_id, used_cores)
                self._resource_reports[report.vm_id] = asdict(report)

        except HTTPException:
            raise

        except Exception as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {"status": "accepted", "vm_id": report.vm_id, "reported_used_cores": used_cores}


    def heartbeat(self, data: dict) -> dict:
        """Accept a User VM heartbeat."""

        message = self._decode_message(data, MessageType.HEARTBEAT)

        vm_id = message.payload.get("vm_id")

        if vm_id != message.sender:
            raise HTTPException(status_code=403, detail="Heartbeat sender mismatch")

        try:
            self.resource_manager.get_vm_state(vm_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=f"Unknown VM: {vm_id}") from exc

        return {"status": "alive", "vm_id": vm_id}


def create_app(server: ReCoreServer) -> FastAPI:
    """Create the FastAPI application."""

    app = FastAPI(title="ReCore Resource Management Server", version="1.0.0")

    app.state.recore_server = server

    @app.get("/health")
    def health():
        return {"status": "running", "scheduler": server.scheduler_name}

    @app.post("/jobs/submit")
    def submit_job(data: dict):
        return server.submit_job(data)

    @app.post("/jobs/allocation")
    def request_allocation(data: dict):
        return server.request_allocation(data)

    @app.post("/jobs/status")
    def update_job_status(data: dict):
        return server.update_job_status(data)

    @app.post("/resources/report")
    def resource_report(data: dict):
        return server.update_resource_report(data)

    @app.post("/heartbeat")
    def heartbeat(data: dict):
        return server.heartbeat(data)

    @app.get("/jobs")
    def list_jobs():
        return [
            {
                "job_id": record.job_id,
                "user_vm_id": record.user_vm_id,
                "status": record.status.value,
                "requested_vcpus": record.request.requested_vcpus,
                "allocation": record.allocation,
                "error": record.error,
            }
            for record in server.job_manager.get_jobs()
        ]

    @app.get("/resources")
    def resource_snapshot():
        return server.resource_manager.snapshot()

    @app.get("/resources/reports")
    def resource_reports():
        return server._resource_reports

    return app


def parse_vm_config(value: str) -> tuple[str, int]:
    """Parse VM configuration in VM_ID:BASELINE_CORES format."""

    try:
        vm_id, cores = value.rsplit(":", 1)
        cores = int(cores)

        if not vm_id or cores < 0:
            raise ValueError

        return vm_id, cores

    except ValueError as exc:
        raise argparse.ArgumentTypeError("VM configuration must use VM_ID:BASELINE_CORES") from exc


def main():
    """Parse command-line arguments and start the server."""

    parser = argparse.ArgumentParser(description="ReCore central resource management server")

    parser.add_argument(
        "--scheduler",
        choices=["FIFO", "ReCore", "RECORE"],
        default="ReCore",
        help="Scheduling algorithm (FIFO or ReCore)",
    )

    parser.add_argument(
        "--host-cores",
        type=int,
        default=psutil.cpu_count(logical=True) or 1,
        help="Total logical CPU cores available on the host",
    )

    parser.add_argument(
        "--reserve-cores",
        type=int,
        default=0,
        help="CPU cores assigned to the reserve pool",
    )

    parser.add_argument(
        "--vm",
        action="append",
        type=parse_vm_config,
        default=[],
        metavar="VM_ID:CORES",
        help="Register a VM and its baseline core allocation; repeatable",
    )

    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Server bind address",
    )

    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Server port",
    )

    args = parser.parse_args()

    resource_manager = ResourceManager(host_total_cores=args.host_cores, reserve_pool_cores=args.reserve_cores)

    for vm_id, cores in args.vm:
        resource_manager.register_vm(vm_id=vm_id, baseline_cores=cores)

    server = ReCoreServer(scheduler_name=args.scheduler, resource_manager=resource_manager)

    app = create_app(server)

    print("=" * 55)
    print("ReCore Central Server")
    print("=" * 55)
    print(f"Scheduler:       {server.scheduler_name}")
    print(f"Host CPU cores:  {args.host_cores}")
    print(f"Reserve cores:   {args.reserve_cores}")
    print(f"Registered VMs:  {len(args.vm)}")
    print(f"Server address:  http://{args.host}:{args.port}")
    print("=" * 55)

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
