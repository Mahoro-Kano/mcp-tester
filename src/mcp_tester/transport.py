"""Transport implementations: stdio (subprocess) and Streamable HTTP (+ SSE)."""
from __future__ import annotations

import json
import os
import queue
import shlex
import signal
import subprocess
import threading
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Union

from .errors import RequestTimeout, TransportError


def _encode(message: Dict[str, Any]) -> str:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"))


class BaseTransport:
    """Common transport interface."""

    def start(self) -> None:  # pragma: no cover - trivial
        pass

    def send(self, message: Dict[str, Any], timeout: Optional[float] = None) -> None:
        raise NotImplementedError

    def receive(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Return the next JSON-RPC message from the server."""
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - trivial
        pass

    @property
    def stderr_text(self) -> str:
        return ""

    def __enter__(self) -> "BaseTransport":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class StdioTransport(BaseTransport):
    """Spawn a local MCP server and talk newline-delimited JSON-RPC over stdin/stdout.

    stderr is captured in a background thread so it can be shown for debugging.
    """

    def __init__(
        self,
        command: Union[str, Sequence[str]],
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        shutdown_timeout: float = 3.0,
    ) -> None:
        if isinstance(command, str):
            self.command: List[str] = shlex.split(command)
        else:
            self.command = [str(c) for c in command]
        if not self.command:
            raise TransportError("empty stdio command")
        self.env = env
        self.cwd = cwd
        self.timeout = timeout
        self.shutdown_timeout = shutdown_timeout
        self.proc: Optional[subprocess.Popen] = None
        self._queue: "queue.Queue[Any]" = queue.Queue()
        self._stderr: List[str] = []
        self._threads: List[threading.Thread] = []
        self._write_lock = threading.Lock()

    def start(self) -> None:
        env = None
        if self.env:
            env = dict(os.environ)
            env.update({str(k): str(v) for k, v in self.env.items()})
        kwargs: Dict[str, Any] = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True
        try:
            self.proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=self.cwd,
                bufsize=0,
                **kwargs,
            )
        except OSError as exc:
            raise TransportError("failed to start server command %r: %s" % (self.command, exc))
        t_out = threading.Thread(target=self._read_stdout, daemon=True)
        t_err = threading.Thread(target=self._read_stderr, daemon=True)
        t_out.start()
        t_err.start()
        self._threads = [t_out, t_err]

    def _read_stdout(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    self._queue.put(json.loads(line))
                except ValueError:
                    self._queue.put({"__invalid__": line})
        except (ValueError, OSError):
            pass
        finally:
            self._queue.put(None)  # EOF marker

    def _read_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        try:
            for raw in iter(self.proc.stderr.readline, b""):
                self._stderr.append(raw.decode("utf-8", errors="replace"))
        except (ValueError, OSError):
            pass

    @property
    def stderr_text(self) -> str:
        return "".join(self._stderr)

    def send(self, message: Dict[str, Any], timeout: Optional[float] = None) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise TransportError("transport not started")
        data = (_encode(message) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise TransportError("failed to write to server stdin: %s" % exc, self.stderr_text)

    def receive(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        timeout = self.timeout if timeout is None else timeout
        try:
            item = self._queue.get(timeout=timeout)
        except queue.Empty:
            raise RequestTimeout(
                "timed out after %.1fs waiting for server response" % timeout, self.stderr_text
            )
        if item is None:
            if self.proc is not None:
                try:
                    self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            for t in self._threads:
                t.join(timeout=0.5)
            code = self.proc.returncode if self.proc is not None else None
            raise TransportError("server closed stdout (exit code %s)" % code, self.stderr_text)
        if isinstance(item, dict) and "__invalid__" in item and len(item) == 1:
            raise TransportError(
                "server emitted non-JSON line on stdout: %r" % item["__invalid__"][:200],
                self.stderr_text,
            )
        return item

    def close(self) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=self.shutdown_timeout)
            except subprocess.TimeoutExpired:
                self._signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=self.shutdown_timeout)
                except subprocess.TimeoutExpired:
                    self._signal(getattr(signal, "SIGKILL", signal.SIGTERM))
                    try:
                        proc.wait(timeout=self.shutdown_timeout)
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def _signal(self, sig: int) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            if os.name == "posix":
                os.killpg(proc.pid, sig)
            else:  # pragma: no cover
                if sig == signal.SIGTERM:
                    proc.terminate()
                else:
                    proc.kill()
        except OSError:
            pass


def parse_sse(text: str) -> List[Any]:
    """Parse a text/event-stream body and return decoded JSON payloads of data events."""
    events: List[Any] = []
    data_lines: List[str] = []

    def flush() -> None:
        if data_lines:
            payload = "\n".join(data_lines)
            del data_lines[:]
            if payload.strip():
                try:
                    events.append(json.loads(payload))
                except ValueError:
                    raise TransportError("invalid JSON in SSE data: %r" % payload[:200])

    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw == "":
            flush()
            continue
        if raw.startswith(":"):
            continue
        field, _, value = raw.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "data":
            data_lines.append(value)
    flush()
    return events


class HttpTransport(BaseTransport):
    """Streamable HTTP transport (JSON-RPC over HTTP POST).

    Accepts both ``application/json`` and ``text/event-stream`` responses and
    tracks the ``Mcp-Session-Id`` header.
    """

    def __init__(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 30.0,
    ) -> None:
        self.url = url
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.session_id: Optional[str] = None
        self.protocol_version: Optional[str] = None
        self._queue: "queue.Queue[Any]" = queue.Queue()

    def _build_headers(self) -> Dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "mcp-tester",
        }
        h.update(self.headers)
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            h["MCP-Protocol-Version"] = self.protocol_version
        return h

    def send(self, message: Dict[str, Any], timeout: Optional[float] = None) -> None:
        timeout = self.timeout if timeout is None else timeout
        body = _encode(message).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, method="POST", headers=self._build_headers())
        expects_response = "id" in message
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                status = resp.status
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            if exc.code == 404 and self.session_id:
                detail = (detail + " (session may have expired)").strip()
            raise TransportError("HTTP %s %s from %s: %s" % (exc.code, exc.reason, self.url, detail))
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason):
                raise RequestTimeout("timed out after %.1fs connecting to %s" % (timeout, self.url))
            raise TransportError("cannot connect to %s: %s" % (self.url, reason))
        except TimeoutError:
            raise RequestTimeout("timed out after %.1fs waiting for %s" % (timeout, self.url))
        except OSError as exc:
            raise TransportError("network error talking to %s: %s" % (self.url, exc))

        if not expects_response or status == 202:
            return
        text = raw.decode("utf-8", errors="replace")
        if not text.strip():
            raise TransportError(
                "empty HTTP response (status %s) for request %r" % (status, message.get("method"))
            )
        messages: List[Any]
        if ctype == "text/event-stream" or text.lstrip().startswith(("event:", "data:", ":")):
            messages = parse_sse(text)
        else:
            try:
                parsed = json.loads(text)
            except ValueError:
                raise TransportError("invalid JSON in HTTP response: %r" % text[:200])
            messages = parsed if isinstance(parsed, list) else [parsed]
        for m in messages:
            self._queue.put(m)

    def receive(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        timeout = self.timeout if timeout is None else timeout
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            raise RequestTimeout("timed out after %.1fs waiting for HTTP response" % timeout)

    def close(self) -> None:
        if not self.session_id:
            return
        # Best-effort session termination (server may reply 405 if unsupported).
        try:
            req = urllib.request.Request(self.url, method="DELETE", headers=self._build_headers())
            urllib.request.urlopen(req, timeout=min(self.timeout, 5.0)).close()
        except Exception:
            pass
        self.session_id = None
