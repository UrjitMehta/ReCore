
"""
Communication protocol definitions for ReCore.

Defines standardized message types and message serialization
for communication between the Windows Server, Root VM, and User VMs.
"""

import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4


class MessageType(str, Enum):
    """Supported communication message types."""

    # User VM -> Windows Server
    JOB_SUBMISSION = "job_submission"
    JOB_STATUS_REQUEST = "job_status_request"

    # User VM -> Root VM
    RESOURCE_REPORT = "resource_report"

    # Root VM -> Windows Server
    ROOT_RESOURCE_UPDATE = "root_resource_update"

    # Windows Server -> Root VM
    RESOURCE_ALLOCATION_REQUEST = "resource_allocation_request"

    # Windows Server -> User VM
    JOB_ALLOCATION = "job_allocation"
    JOB_COMPLETED = "job_completed"
    JOB_FAILED = "job_failed"

    # General communication
    HEARTBEAT = "heartbeat"
    ACKNOWLEDGEMENT = "acknowledgement"
    ERROR = "error"


class ProtocolError(Exception):
    """Raised when a communication message is invalid."""


class Message:
    """Standard message exchanged between ReCore components."""

    def __init__(
        self,
        message_type: MessageType,
        sender: str,
        receiver: str,
        payload: dict[str, Any] | None = None,
        message_id: str | None = None,
        timestamp: str | None = None,
    ):
        if not sender.strip():
            raise ProtocolError("Message sender cannot be empty")

        if not receiver.strip():
            raise ProtocolError("Message receiver cannot be empty")

        self.message_id = message_id or str(uuid4())
        self.message_type = MessageType(message_type)
        self.sender = sender
        self.receiver = receiver
        self.timestamp = timestamp or datetime.now(
            timezone.utc
        ).isoformat()
        self.payload = payload or {}

    def to_dict(self) -> dict[str, Any]:
        """Convert the message into a JSON-compatible dictionary."""

        return {
            "message_id": self.message_id,
            "message_type": self.message_type.value,
            "sender": self.sender,
            "receiver": self.receiver,
            "timestamp": self.timestamp,
            "payload": self.payload,
        }

    def to_json(self) -> str:
        """Serialize the message into JSON."""

        return json.dumps(self.to_dict())

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        """Reconstruct a Message from a dictionary."""

        required_fields = {
            "message_type",
            "sender",
            "receiver",
        }

        missing = required_fields - data.keys()

        if missing:
            raise ProtocolError(
                f"Missing message fields: {', '.join(sorted(missing))}"
            )

        try:
            return cls(
                message_id=data.get("message_id"),
                message_type=data["message_type"],
                sender=data["sender"],
                receiver=data["receiver"],
                timestamp=data.get("timestamp"),
                payload=data.get("payload", {}),
            )
        except (ValueError, TypeError) as exc:
            raise ProtocolError(f"Invalid message: {exc}") from exc

    @classmethod
    def from_json(cls, raw_message: str) -> "Message":
        """Deserialize a JSON message."""

        try:
            data = json.loads(raw_message)
        except json.JSONDecodeError as exc:
            raise ProtocolError("Message is not valid JSON") from exc

        if not isinstance(data, dict):
            raise ProtocolError("Message JSON must contain an object")

        return cls.from_dict(data)