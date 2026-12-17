"""Exception types used across mcp-tester."""
from __future__ import annotations

from typing import Any, Optional


class MCPTesterError(Exception):
    """Base class for mcp-tester errors."""


class TransportError(MCPTesterError):
    """Connection / transport level failure (process died, HTTP error, timeout...)."""

    def __init__(self, message: str, stderr: str = "") -> None:
        super().__init__(message)
        self.stderr = stderr


class RequestTimeout(TransportError):
    """A request did not complete within the configured timeout."""


class ProtocolError(MCPTesterError):
    """The peer returned a JSON-RPC error response or an invalid message."""

    def __init__(self, message: str, code: Optional[int] = None, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class SuiteError(MCPTesterError):
    """A test suite file is invalid."""
