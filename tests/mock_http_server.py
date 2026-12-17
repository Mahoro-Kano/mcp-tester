#!/usr/bin/env python3
"""Local mock MCP server over Streamable HTTP for tests and demos.

Endpoints:
* POST /mcp  - JSON responses (application/json)
* POST /sse  - Server-Sent Events responses (text/event-stream)
* POST /bad  - responds with HTTP 500

Run standalone: python tests/mock_http_server.py [port]  (prints the chosen port)
"""
from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mock_server  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    sessions = set()
    seen_session_headers = []  # session ids received on non-initialize requests

    def log_message(self, *args):  # silence
        pass

    def _send(self, status, body=b"", ctype="application/json", extra=None):
        self.send_response(status)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_DELETE(self):
        sid = self.headers.get("Mcp-Session-Id")
        Handler.sessions.discard(sid)
        self._send(200)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        path = self.path.split("?")[0]
        if path == "/bad":
            self._send(500, b"internal mock failure", "text/plain")
            return
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            self._send(400, b'{"error": "bad json"}')
            return
        extra = {}
        if msg.get("method") == "initialize":
            sid = uuid.uuid4().hex
            Handler.sessions.add(sid)
            extra["Mcp-Session-Id"] = sid
        else:
            Handler.seen_session_headers.append(self.headers.get("Mcp-Session-Id"))
        if "id" not in msg:
            self._send(202)
            return
        result, error = mock_server.handle(msg)
        if error is not None:
            resp = {"jsonrpc": "2.0", "id": msg["id"], "error": error}
        else:
            resp = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        payload = json.dumps(resp)
        if path == "/sse":
            body = ": comment\n\nevent: message\ndata: %s\n\n" % payload
            self._send(200, body.encode("utf-8"), "text/event-stream", extra)
        else:
            self._send(200, payload.encode("utf-8"), "application/json", extra)


def start_server(port=0):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    server = start_server(port)
    print(server.server_address[1], flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
