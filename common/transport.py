
"""
HTTP transport layer for ReCore.

Provides a reusable client for sending protocol messages
between the Windows Server, Root VM, and User VMs.
"""

from typing import Any

import requests

from common.protocol import Message, ProtocolError


class TransportError(Exception):
    """Raised when message delivery fails."""


class HTTPTransport:
    """HTTP-based communication between ReCore components."""

    def __init__(
        self,
        timeout: float = 10.0,
        verify_ssl: bool = True,
    ):
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self.session = requests.Session()

    def send(
        self,
        endpoint: str,
        message: Message,
    ) -> dict[str, Any]:
        """
        Send a protocol message to another ReCore component.

        Args:
            endpoint: Full HTTP endpoint, including route.
            message: Message to transmit.

        Returns:
            Response body as a dictionary.

        Raises:
            TransportError: If delivery or response validation fails.
        """

        if not endpoint.startswith(("http://", "https://")):
            raise TransportError("Endpoint must use HTTP or HTTPS")

        try:
            response = self.session.post(
                endpoint,
                json=message.to_dict(),
                timeout=self.timeout,
                verify=self.verify_ssl,
            )

            response.raise_for_status()

            try:
                result = response.json()
            except requests.exceptions.JSONDecodeError as exc:
                raise TransportError(
                    "Receiver returned an invalid JSON response"
                ) from exc

            if not isinstance(result, dict):
                raise TransportError(
                    "Receiver response must be a JSON object"
                )

            return result

        except requests.RequestException as exc:
            raise TransportError(
                f"Failed to deliver message to {endpoint}: {exc}"
            ) from exc

    def close(self) -> None:
        """Close the underlying HTTP session."""

        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
