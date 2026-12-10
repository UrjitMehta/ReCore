
"""
root_node.py

Root VM communication intermediary for ReCore.

Responsibilities:
    - Receive messages from User VMs.
    - Validate message envelopes and message types.
    - Forward messages to the central Windows Server.
    - Return server responses to the originating User VM.
    - Keep User VMs isolated from direct server communication.

The Root VM does not:
    - Schedule jobs.
    - Own the ResourceManager.
    - Manage the reserve pool.
    - Make resource allocation decisions.
"""

import argparse
import time
from collections import deque
from typing import Any

import uvicorn

from fastapi import FastAPI, HTTPException, Request

from common.protocol import Message, MessageType, ProtocolError
from common.transport import HTTPTransport, TransportError


class RootNodeError(Exception):
    """Base exception for Root VM communication errors."""


class RootNode:
    """Communication intermediary between User VMs and Windows Server."""

    def __init__(self, server_url: str):

        if not server_url:
            raise ValueError("server_url cannot be empty")

        self.server_url = server_url.rstrip("/")

        # CPU resizing makes some replies take longer than the 10 s default.
        self.transport = HTTPTransport(timeout=60.0)

        # Each endpoint preserves the existing UserVMClient contract.
        self.endpoints = {
            "/jobs/submit": MessageType.JOB_SUBMISSION,
            "/jobs/allocation": MessageType.RESOURCE_ALLOCATION_REQUEST,
            "/jobs/status": None,
            "/resources/report": MessageType.RESOURCE_REPORT,
            "/heartbeat": MessageType.HEARTBEAT,
        }

    def forward_message(self, endpoint: str, data: dict[str, Any]) -> dict[str, Any]:
        """Validate and forward a User VM message to Windows Server."""

        if endpoint not in self.endpoints:
            raise HTTPException(status_code=404, detail="Unsupported Root communication endpoint")

        try:
            message = Message.from_dict(data)

        except (ProtocolError, TypeError, ValueError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid message: {exc}") from exc

        if not isinstance(message.payload, dict):
            raise HTTPException(status_code=400, detail="Message payload must be an object")

        if message.receiver != "ROOT":
            raise HTTPException(status_code=400, detail="Message receiver must be ROOT")

        expected_type = self.endpoints[endpoint]

        if expected_type is not None and message.message_type != expected_type:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unexpected message type for {endpoint}: "
                    f"{message.message_type.value}"
                ),
            )

        if endpoint == "/jobs/status":
            if message.message_type not in (MessageType.JOB_STATUS_REQUEST, MessageType.JOB_COMPLETED, MessageType.JOB_FAILED):
                raise HTTPException(status_code=400, detail="Unsupported job status message type")

        server_endpoint = self.server_url + endpoint

        try:
            return self.transport.send(server_endpoint, message)

        except TransportError as exc:
            raise HTTPException(status_code=502, detail=f"Windows Server communication failed: {exc}") from exc

        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Message forwarding failed: {exc}") from exc

    def close(self) -> None:
        """Close the HTTP transport."""

        self.transport.close()


class TrafficLog:
    """What passed through the Root VM, for the monitoring page."""

    def __init__(self):
        self.events = deque(maxlen=200)
        self.senders: dict[str, dict] = {}

    def record(self, endpoint: str, data: dict, source_ip: str, outcome: str, milliseconds: float):
        sender = str(data.get("sender", "?"))
        kind = str(data.get("message_type", "?"))
        entry = self.senders.setdefault(sender, {"ip": source_ip, "counts": {}, "last_seen": 0.0, "last_action": 0.0})
        entry.update(ip=source_ip, last_seen=time.time())
        entry["counts"][endpoint] = entry["counts"].get(endpoint, 0) + 1

        # Heartbeats, usage reports and empty polls are only counted.
        quiet = endpoint in ("/heartbeat", "/resources/report") or outcome == "waiting"

        if quiet and not outcome.startswith("error"):
            return

        entry["last_action"] = time.time()
        job = data.get("payload", {}) if isinstance(data.get("payload"), dict) else {}
        job_id = job.get("job_id") or (job.get("job") or {}).get("job_id")
        self.events.append({
            "time": time.time(), "from": sender, "ip": source_ip, "endpoint": endpoint,
            "type": kind, "job_id": job_id, "answer": outcome, "ms": round(milliseconds),
        })

    def snapshot(self) -> dict:
        return {"now": time.time(), "senders": dict(self.senders), "events": list(self.events)}


def create_app(root: RootNode) -> FastAPI:
    """Create the Root VM FastAPI application."""

    app = FastAPI(title="ReCore Root VM", version="1.0.0")

    app.state.root_node = root

    @app.get("/health")
    def health():
        return {"status": "running", "role": "ROOT_INTERMEDIARY", "windows_server": root.server_url}

    traffic = TrafficLog()

    def forward(endpoint: str, data: dict, request: Request):
        source = request.client.host if request.client else "?"
        started = time.time()
        outcome = "error"

        try:
            reply = root.forward_message(endpoint, data)
            outcome = str(reply.get("job_status") or reply.get("status") or "ok")
            return reply

        except HTTPException as exc:
            outcome = f"error {exc.status_code}"
            raise

        finally:
            traffic.record(endpoint, data, source, outcome, 1000 * (time.time() - started))

    @app.get("/traffic")
    def recent_traffic():
        return traffic.snapshot()

    @app.post("/jobs/submit")
    def submit_job(data: dict, request: Request):
        return forward("/jobs/submit", data, request)

    @app.post("/jobs/allocation")
    def request_allocation(data: dict, request: Request):
        return forward("/jobs/allocation", data, request)

    @app.post("/jobs/status")
    def update_job_status(data: dict, request: Request):
        return forward("/jobs/status", data, request)

    @app.post("/resources/report")
    def resource_report(data: dict, request: Request):
        return forward("/resources/report", data, request)

    @app.post("/heartbeat")
    def heartbeat(data: dict, request: Request):
        return forward("/heartbeat", data, request)

    @app.on_event("shutdown")
    def shutdown():
        root.close()

    return app


def main():
    """Start the Root VM communication service."""

    parser = argparse.ArgumentParser(description="ReCore Root VM communication intermediary")

    parser.add_argument("--server-url", required=True, help="Windows Server base URL reachable from Root VM")

    parser.add_argument("--host", default="0.0.0.0", help="Root VM bind address")

    parser.add_argument("--port", type=int, default=8000, help="Root VM communication port")

    args = parser.parse_args()

    root = RootNode(server_url=args.server_url)

    app = create_app(root)

    print("=" * 55)
    print("ReCore Root VM")
    print("=" * 55)
    print("Role:             Communication intermediary")
    print(f"Windows Server:   {args.server_url}")
    print(f"Root address:     http://{args.host}:{args.port}")
    print("=" * 55)

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
