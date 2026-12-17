from __future__ import annotations

import os
import sys
import time
import unittest

from _helpers import mock_command
import mock_http_server
from mock_http_server import Handler

from mcp_tester.client import MCPClient
from mcp_tester.errors import ProtocolError, RequestTimeout, TransportError
from mcp_tester.transport import HttpTransport, StdioTransport, parse_sse


class StdioTransportTests(unittest.TestCase):
    def test_roundtrip_and_stderr_capture(self):
        with MCPClient.for_target(mock_command()) as c:
            init = c.initialize()
            self.assertEqual(init["serverInfo"]["name"], "mock-mcp-server")
            self.assertEqual(c.ping(), {})
            self.assertTrue(any(n.get("method") == "notifications/message" for n in c.notifications))
            names = [t["name"] for t in c.list_tools()]
            self.assertIn("echo", names)
            self.assertEqual(c.call_tool("echo", {"text": "hi"})["content"][0]["text"], "hi")
            self.assertEqual(len(c.list_resources()), 2)
            self.assertIn("readme", c.read_resource("mock://readme")["contents"][0]["text"])
            self.assertEqual(len(c.list_prompts()), 2)
            self.assertIn("Hello, Bo!", c.get_prompt("greet", {"name": "Bo"})["messages"][0]["content"]["text"])
            self.assertTrue(all(r.elapsed_ms >= 0 for r in c.history))
            self.assertIn("initialize", [r.method for r in c.history])
        self.assertIn("mock server starting", c.stderr_text)
        self.assertIn("client initialized", c.stderr_text)

    def test_string_command(self):
        with MCPClient.for_target(" ".join(mock_command())) as c:
            self.assertIn("protocolVersion", c.initialize())

    def test_protocol_error(self):
        with MCPClient.for_target(mock_command()) as c:
            c.initialize()
            with self.assertRaises(ProtocolError) as ctx:
                c.call_tool("nope")
            self.assertEqual(ctx.exception.code, -32602)
            with self.assertRaises(ProtocolError):
                c.read_resource("mock://missing")

    def test_graceful_shutdown(self):
        c = MCPClient.for_target(mock_command())
        c.start()
        c.initialize()
        proc = c.transport.proc
        c.close()
        self.assertIsNotNone(proc.poll())

    def test_shutdown_kills_unresponsive_server(self):
        script = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)\n"
        t = StdioTransport([sys.executable, "-c", script], shutdown_timeout=0.3)
        t.start()
        start = time.perf_counter()
        t.close()
        self.assertLess(time.perf_counter() - start, 5)
        self.assertIsNotNone(t.proc.poll())

    def test_server_exits_early_reports_stderr(self):
        env = {"MOCK_EXIT_EARLY": "1"}
        c = MCPClient.for_target(mock_command(), env=env, timeout=5)
        c.start()
        try:
            with self.assertRaises(TransportError) as ctx:
                c.initialize()
            self.assertIn("crashed on startup", ctx.exception.stderr)
        finally:
            c.close()

    def test_non_json_stdout(self):
        c = MCPClient.for_target(mock_command(), env={"MOCK_NOISE": "1"}, timeout=5)
        c.start()
        try:
            with self.assertRaises(TransportError) as ctx:
                c.initialize()
            self.assertIn("non-JSON", str(ctx.exception))
        finally:
            c.close()

    def test_timeout(self):
        c = MCPClient.for_target(mock_command(), env={"MOCK_HANG": "1"}, timeout=5)
        c.start()
        try:
            c.initialize()
            with self.assertRaises(RequestTimeout):
                c.request("tools/call", {"name": "echo", "arguments": {"text": "x"}}, timeout=0.5)
        finally:
            c.close()

    def test_missing_executable(self):
        c = MCPClient.for_target(["/nonexistent/mcp-server-binary"])
        with self.assertRaises(TransportError):
            c.start()

    def test_env_passed(self):
        c = MCPClient.for_target(mock_command(), env={"MOCK_NO_PROMPTS": "1"})
        with c:
            init = c.initialize()
            self.assertNotIn("prompts", init["capabilities"])


class SSEParseTests(unittest.TestCase):
    def test_parse(self):
        body = ': ping\r\n\r\nevent: message\r\ndata: {"jsonrpc":"2.0",\r\ndata: "id":1,"result":{}}\r\n\r\n'
        events = parse_sse(body)
        self.assertEqual(events, [{"jsonrpc": "2.0", "id": 1, "result": {}}])

    def test_multiple(self):
        body = 'data: {"method":"notifications/x"}\n\ndata: {"id": 2, "result": 1}\n\n'
        self.assertEqual(len(parse_sse(body)), 2)

    def test_invalid(self):
        with self.assertRaises(TransportError):
            parse_sse("data: not json\n\n")


class HttpTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = mock_http_server.start_server()
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def url(self, path):
        return "http://127.0.0.1:%d/%s" % (self.port, path)

    def _exercise(self, path):
        Handler.seen_session_headers.clear()
        with MCPClient.for_target(self.url(path)) as c:
            init = c.initialize()
            self.assertEqual(init["protocolVersion"], "2025-06-18")
            self.assertTrue(c.session_id)
            self.assertIn("echo", [t["name"] for t in c.list_tools()])
            self.assertEqual(c.call_tool("add", {"a": 1, "b": 2})["structuredContent"], {"sum": 3})
            self.assertEqual(c.ping(), {})
            sid = c.session_id
        self.assertTrue(Handler.seen_session_headers)
        self.assertTrue(all(h == sid for h in Handler.seen_session_headers))

    def test_json_responses(self):
        self._exercise("mcp")

    def test_sse_responses(self):
        self._exercise("sse")

    def test_custom_headers(self):
        t = HttpTransport(self.url("mcp"), headers={"X-Test": "1"})
        self.assertEqual(t._build_headers()["X-Test"], "1")

    def test_http_error(self):
        c = MCPClient.for_target(self.url("bad"))
        with c:
            with self.assertRaises(TransportError) as ctx:
                c.initialize()
            self.assertIn("HTTP 500", str(ctx.exception))

    def test_connection_refused(self):
        c = MCPClient.for_target("http://127.0.0.1:9/", timeout=3)
        with c:
            with self.assertRaises(TransportError):
                c.initialize()

    def test_target_detection(self):
        self.assertIsInstance(MCPClient.for_target("http://x/mcp").transport, HttpTransport)
        self.assertIsInstance(MCPClient.for_target("https://x/mcp").transport, HttpTransport)
        self.assertIsInstance(MCPClient.for_target("http://x/mcp", stdio=True).transport, StdioTransport)
        self.assertIsInstance(MCPClient.for_target(["python", "s.py"]).transport, StdioTransport)


if __name__ == "__main__":
    unittest.main()
