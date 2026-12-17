"""High-level MCP client built on top of the transports."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

from . import __version__
from .errors import ProtocolError, RequestTimeout, TransportError
from .transport import BaseTransport, HttpTransport, StdioTransport

LATEST_PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")


@dataclass
class CallRecord:
    """Timing information for one JSON-RPC request."""

    method: str
    elapsed_ms: float
    ok: bool
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"method": self.method, "elapsed_ms": round(self.elapsed_ms, 3), "ok": self.ok}
        if self.error:
            d["error"] = self.error
        return d


@dataclass
class RawResponse:
    """Full JSON-RPC response envelope plus timing (used by validators)."""

    message: Any
    elapsed_ms: float
    result: Any = None
    error: Optional[Dict[str, Any]] = None


class MCPClient:
    """Minimal synchronous MCP client."""

    def __init__(self, transport: BaseTransport, timeout: float = 30.0,
                 protocol_version: str = LATEST_PROTOCOL_VERSION) -> None:
        self.transport = transport
        self.timeout = timeout
        self.protocol_version = protocol_version
        self._next_id = 0
        self.history: List[CallRecord] = []
        self.notifications: List[Dict[str, Any]] = []
        self.server_requests: List[Dict[str, Any]] = []
        self.initialize_result: Optional[Dict[str, Any]] = None
        self.initialize_response: Optional[RawResponse] = None
        self.initialized = False

    # ------------------------------------------------------------------ setup
    @staticmethod
    def for_target(
        target: Union[str, List[str]],
        timeout: float = 30.0,
        env: Optional[Dict[str, str]] = None,
        headers: Optional[Dict[str, str]] = None,
        cwd: Optional[str] = None,
        stdio: bool = False,
    ) -> "MCPClient":
        transport: BaseTransport
        if isinstance(target, str) and not stdio and target.startswith(("http://", "https://")):
            transport = HttpTransport(target, headers=headers, timeout=timeout)
        else:
            transport = StdioTransport(target, env=env, cwd=cwd, timeout=timeout)
        return MCPClient(transport, timeout=timeout)

    def start(self) -> "MCPClient":
        self.transport.start()
        return self

    def close(self) -> None:
        self.transport.close()

    def __enter__(self) -> "MCPClient":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @property
    def stderr_text(self) -> str:
        return self.transport.stderr_text

    @property
    def session_id(self) -> Optional[str]:
        return getattr(self.transport, "session_id", None)

    # --------------------------------------------------------------- plumbing
    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def request_raw(self, method: str, params: Optional[Dict[str, Any]] = None,
                    timeout: Optional[float] = None) -> RawResponse:
        """Send a request and return the raw envelope (does not raise on JSON-RPC errors)."""
        timeout = self.timeout if timeout is None else timeout
        req_id = self._new_id()
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        start = time.perf_counter()
        deadline = start + timeout
        try:
            self.transport.send(msg, timeout=timeout)
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    raise RequestTimeout("timed out after %.1fs waiting for response to %s" % (timeout, method),
                                         self.stderr_text)
                incoming = self.transport.receive(timeout=remaining)
                if isinstance(incoming, list):  # legacy batch
                    found = None
                    for item in incoming:
                        if isinstance(item, dict) and item.get("id") == req_id and "method" not in item:
                            found = item
                        else:
                            self._handle_async(item)
                    if found is None:
                        continue
                    incoming = found
                if not isinstance(incoming, dict):
                    raise TransportError("invalid JSON-RPC message (not an object): %r" % (incoming,))
                if "method" in incoming:
                    self._handle_async(incoming)
                    continue
                if incoming.get("id") != req_id:
                    # Response for another/unknown request; ignore.
                    continue
                break
        except Exception as exc:
            elapsed = (time.perf_counter() - start) * 1000.0
            self.history.append(CallRecord(method, elapsed, False, str(exc)))
            raise
        elapsed = (time.perf_counter() - start) * 1000.0
        err = incoming.get("error")
        err_text = None
        if err is not None:
            err_text = str(err.get("message") if isinstance(err, dict) else err)
        self.history.append(CallRecord(method, elapsed, err is None, err_text))
        if err is not None and not isinstance(err, dict):
            err = {"message": str(err)}
        return RawResponse(incoming, elapsed, incoming.get("result"), err)

    def _handle_async(self, incoming: Any) -> None:
        if not isinstance(incoming, dict):
            return
        if "method" in incoming and "id" in incoming:
            # Server -> client request. Answer ping, reject anything else.
            self.server_requests.append(incoming)
            if incoming.get("method") == "ping":
                reply: Dict[str, Any] = {"jsonrpc": "2.0", "id": incoming["id"], "result": {}}
            else:
                reply = {"jsonrpc": "2.0", "id": incoming["id"],
                         "error": {"code": -32601, "message": "Method not found"}}
            try:
                self.transport.send(reply)
            except TransportError:
                pass
        elif "method" in incoming:
            self.notifications.append(incoming)

    def request(self, method: str, params: Optional[Dict[str, Any]] = None,
                timeout: Optional[float] = None) -> Any:
        """Send a request and return the result; raise ProtocolError on JSON-RPC errors."""
        raw = self.request_raw(method, params, timeout)
        if raw.error is not None:
            raise ProtocolError(
                "%s failed: %s (code %s)" % (method, raw.error.get("message"), raw.error.get("code")),
                raw.error.get("code"),
                raw.error.get("data"),
            )
        if not isinstance(raw.message, dict) or "result" not in raw.message:
            raise ProtocolError("%s: response has neither result nor error" % method)
        return raw.result

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.transport.send(msg, timeout=self.timeout)

    def last_elapsed_ms(self) -> float:
        return self.history[-1].elapsed_ms if self.history else 0.0

    # ------------------------------------------------------------- operations
    def initialize(self) -> Dict[str, Any]:
        params = {
            "protocolVersion": self.protocol_version,
            "capabilities": {},
            "clientInfo": {"name": "mcp-tester", "version": __version__},
        }
        raw = self.request_raw("initialize", params)
        self.initialize_response = raw
        if raw.error is not None:
            raise ProtocolError("initialize failed: %s (code %s)" % (raw.error.get("message"), raw.error.get("code")),
                                raw.error.get("code"), raw.error.get("data"))
        result = raw.result
        self.initialize_result = result if isinstance(result, dict) else {}
        negotiated = self.initialize_result.get("protocolVersion")
        if isinstance(negotiated, str) and isinstance(self.transport, HttpTransport):
            self.transport.protocol_version = negotiated
        self.notify("notifications/initialized")
        self.initialized = True
        return result

    def ping(self) -> Any:
        return self.request("ping", {})

    def _list_all(self, method: str, key: str) -> Any:
        items: List[Any] = []
        cursor: Optional[str] = None
        for _ in range(1000):
            params = {"cursor": cursor} if cursor else {}
            result = self.request(method, params)
            if not isinstance(result, dict):
                return result
            page = result.get(key)
            if not isinstance(page, list):
                # Return raw value so validators can report the problem.
                return page
            items.extend(page)
            cursor = result.get("nextCursor")
            if not cursor or not isinstance(cursor, str):
                break
        return items

    def list_tools(self) -> Any:
        return self._list_all("tools/list", "tools")

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        return self.request("tools/call", {"name": name, "arguments": arguments or {}})

    def list_resources(self) -> Any:
        return self._list_all("resources/list", "resources")

    def read_resource(self, uri: str) -> Any:
        return self.request("resources/read", {"uri": uri})

    def list_prompts(self) -> Any:
        return self._list_all("prompts/list", "prompts")

    def get_prompt(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        params: Dict[str, Any] = {"name": name}
        if arguments:
            params["arguments"] = arguments
        return self.request("prompts/get", params)

    def capabilities(self) -> Dict[str, Any]:
        caps = (self.initialize_result or {}).get("capabilities")
        return caps if isinstance(caps, dict) else {}
