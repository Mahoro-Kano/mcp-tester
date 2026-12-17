from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

from _helpers import MOCK_SERVER, mock_command, mock_target, run_cli, run_cli_json
import mock_http_server

from mcp_tester.errors import SuiteError
from mcp_tester.runner import extract_path, json_contains, load_suite_file, parse_json_path, run_suite_file

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")


class TempDirMixin:
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, content):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            if not isinstance(content, str):
                content = json.dumps(content)
            fh.write(content)
        return path


def suite(tests, **server):
    srv = {"command": mock_command(), "timeout": 10}
    srv.update(server)
    return {"name": "t", "server": srv, "tests": tests}


class JsonPathTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_json_path("$"), [])
        self.assertEqual(parse_json_path("$.a.b[0].c"), ["a", "b", 0, "c"])
        self.assertEqual(parse_json_path("$['x y']"), ["x y"])

    def test_extract(self):
        doc = {"a": {"b": [1, {"c": 2}]}}
        self.assertEqual(extract_path(doc, "$.a.b[1].c"), 2)
        self.assertEqual(extract_path(doc, "a.b[0]"), 1)

    def test_contains(self):
        self.assertTrue(json_contains({"a": 1, "b": [1, 2]}, {"a": 1, "b": [2]}))
        self.assertFalse(json_contains({"a": 1}, {"a": 2}))
        self.assertFalse(json_contains({"a": 1}, {"b": 1}))
        self.assertFalse(json_contains({"a": 1}, True))


class SuiteLoadingTests(TempDirMixin, unittest.TestCase):
    def test_examples_load(self):
        for name in ("mock_suite.yaml", "mock_suite.json", "http_suite.yaml"):
            data = load_suite_file(os.path.join(EXAMPLES, name))
            self.assertIn("tests", data)

    def test_invalid_suites(self):
        bad = [
            {"tests": []},
            {"server": {}, "tests": []},
            {"server": {"command": "x"}, "tests": [{"type": "nope"}]},
            {"server": {"command": "x"}, "tests": [{"type": "call_tool"}]},
            {"server": {"command": "x"}, "tests": [{"type": "ping", "expect": {"unknown_key": 1}}]},
            {"server": {"command": "x", "timeout": "slow"}, "tests": []},
            [],
        ]
        for i, data in enumerate(bad):
            path = self.write("bad%d.json" % i, data)
            with self.assertRaises(SuiteError, msg=repr(data)):
                load_suite_file(path)
        with self.assertRaises(SuiteError):
            load_suite_file(os.path.join(self.tmp, "missing.json"))
        with self.assertRaises(SuiteError):
            load_suite_file(self.write("broken.json", "{not json"))
        with self.assertRaises(SuiteError):
            load_suite_file(self.write("broken.yaml", "a: [1\n"))


class RunnerTests(TempDirMixin, unittest.TestCase):
    def run_tests(self, tests, **server):
        path = self.write("suite.json", suite(tests, **server))
        return run_suite_file(path)

    def test_passing_suite_json(self):
        res = self.run_tests([
            {"name": "hs", "type": "handshake", "expect": {"protocol_version": "2025-06-18"}},
            {"name": "lt", "type": "list_tools", "expect": {"tools_exist": ["echo", "add"], "tools_absent": ["zzz"]}},
            {"name": "lr", "type": "list_resources", "expect": {"resources_exist": ["mock://readme"]}},
            {"name": "lp", "type": "list_prompts", "expect": {"prompts_exist": ["greet"]}},
            {"name": "echo", "type": "call_tool", "tool": "echo", "arguments": {"text": "hello"},
             "expect": {"is_error": False, "contains": "hell", "not_contains": "bye", "regex": "^h.*o$",
                        "max_ms": 5000}},
            {"name": "add", "type": "call_tool", "tool": "add", "arguments": {"a": 2, "b": 3},
             "expect": {"json_equals": {"path": "$.sum", "value": 5}, "json_contains": {"sum": 5}}},
            {"name": "fail", "type": "call_tool", "tool": "fail_tool", "expect": {"is_error": True}},
            {"name": "res", "type": "read_resource", "uri": "mock://config",
             "expect": {"json_equals": [{"path": "retries", "value": 3}], "contains": "debug"}},
            {"name": "prompt", "type": "get_prompt", "prompt": "greet", "arguments": {"name": "x"},
             "expect": {"contains": "Hello, x!"}},
            {"name": "ping", "type": "ping"},
        ])
        self.assertTrue(res.ok, [t.to_dict() for t in res.tests])
        self.assertEqual(res.passed, 10)

    def test_yaml_suite_relative_command(self):
        rel = os.path.relpath(MOCK_SERVER, self.tmp)
        text = "server:\n  command: [python3, %s]\ntests:\n  - type: handshake\n" % rel
        res = run_suite_file(self.write("s.yaml", text))
        self.assertTrue(res.ok, res.to_dict())

    def test_failing_assertions(self):
        res = self.run_tests([
            {"name": "missing tool", "type": "list_tools", "expect": {"tools_exist": ["zzz"]}},
            {"name": "wrong text", "type": "call_tool", "tool": "echo", "arguments": {"text": "a"},
             "expect": {"contains": "b", "not_contains": "a", "regex": "^b", "json_equals": {"x": 1}}},
            {"name": "unexpected error", "type": "call_tool", "tool": "fail_tool"},
            {"name": "expected error but ok", "type": "call_tool", "tool": "echo", "arguments": {"text": "a"},
             "expect": {"is_error": True}},
            {"name": "too slow", "type": "call_tool", "tool": "slow", "arguments": {"ms": 100},
             "expect": {"max_ms": 1}},
            {"name": "bad result", "type": "call_tool", "tool": "bad_result"},
            {"name": "schemas", "type": "validate_schemas", "expect": {"no_schema_errors": True}},
            {"name": "warnings", "type": "validate_schemas",
             "expect": {"no_schema_errors": False, "max_schema_warnings": 0}},
            {"name": "rpc error", "type": "call_tool", "tool": "does_not_exist"},
            {"name": "missing resource", "type": "read_resource", "uri": "mock://nope"},
            {"name": "json mismatch", "type": "call_tool", "tool": "add", "arguments": {"a": 1, "b": 1},
             "expect": {"json_equals": {"path": "$.sum", "value": 3}, "json_contains": {"sum": 3}}},
            {"name": "wrong version", "type": "handshake", "expect": {"protocol_version": "1999-01-01"}},
        ])
        self.assertFalse(res.ok)
        self.assertEqual(res.failed, 12, [t.to_dict() for t in res.tests if t.status != "failed"])

    def test_connection_error(self):
        res = self.run_tests([{"type": "handshake"}], command=["/nonexistent/binary"])
        self.assertIsNotNone(res.error)
        res = self.run_tests([{"type": "handshake"}], command=mock_command(), env={"MOCK_EXIT_EARLY": "1"})
        self.assertIsNotNone(res.error)


class HttpSuiteTests(TempDirMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = mock_http_server.start_server()
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_http_and_sse_suites(self):
        for path in ("mcp", "sse"):
            data = {"server": {"url": "http://127.0.0.1:%d/%s" % (self.port, path)},
                    "tests": [{"type": "handshake"},
                              {"type": "call_tool", "tool": "echo", "arguments": {"text": "http"},
                               "expect": {"contains": "http"}}]}
            res = run_suite_file(self.write("h_%s.json" % path, data))
            self.assertTrue(res.ok, res.to_dict())


class CLITests(TempDirMixin, unittest.TestCase):
    def test_version_and_help(self):
        code, out, _ = run_cli("--version")
        self.assertEqual(code, 0)
        self.assertIn("0.1.0", out)
        code, out, _ = run_cli("--help")
        self.assertEqual(code, 0)
        for cmd in ("inspect", "validate", "call", "bench", "test", "init"):
            self.assertIn(cmd, out)
        code, _, _ = run_cli()
        self.assertEqual(code, 2)
        code, _, _ = run_cli("bogus")
        self.assertEqual(code, 2)

    def test_inspect(self):
        code, out, _ = run_cli("inspect", *mock_command())
        self.assertEqual(code, 0)
        self.assertIn("mock-mcp-server", out)
        self.assertIn("echo(", out)
        self.assertIn("mock://readme", out)
        self.assertIn("greet(", out)
        code, data, _ = run_cli_json("inspect", mock_target(), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["protocolVersion"], "2025-06-18")
        self.assertEqual(len(data["tools"]), 7)
        self.assertEqual(data["summary"]["error"], 1)

    def test_inspect_errors(self):
        code, _, err = run_cli("inspect", "/nonexistent/binary")
        self.assertEqual(code, 2)
        self.assertIn("failed to start", err)
        code, _, _ = run_cli("inspect")
        self.assertEqual(code, 2)
        code, data, _ = run_cli_json("inspect", "--json", *mock_command(), "--timeout", "2", "--env",
                                     "MOCK_EXIT_EARLY=1")
        self.assertEqual(code, 2)
        self.assertIn("crashed", data["server_stderr"])

    def test_validate(self):
        code, out, _ = run_cli("validate", *mock_command())
        self.assertEqual(code, 1)
        self.assertIn("missing_field", out)
        code, data, _ = run_cli_json("validate", *mock_command(), "--json")
        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["summary"]["error"], 1)

    def test_call(self):
        code, out, _ = run_cli("call", *mock_command(), "echo", "--args", '{"text": "hello"}')
        self.assertEqual(code, 0)
        self.assertIn("hello", out)
        code, data, _ = run_cli_json("call", mock_target(), "add", "--args", '{"a": 1, "b": 2}', "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["result"]["structuredContent"], {"sum": 3})
        self.assertGreaterEqual(data["elapsed_ms"], 0)
        code, out, _ = run_cli("call", *mock_command(), "echo", "--args", "{}", "--validate-args")
        self.assertEqual(code, 1)
        self.assertIn("missing required", out)
        code, _, _ = run_cli("call", *mock_command(), "fail_tool")
        self.assertEqual(code, 1)
        code, _, _ = run_cli("call", *mock_command(), "bad_result")
        self.assertEqual(code, 1)
        code, out, _ = run_cli("call", *mock_command(), "nope")
        self.assertEqual(code, 1)
        self.assertIn("Unknown tool", out)
        code, _, err = run_cli("call", *mock_command(), "echo", "--args", "{bad")
        self.assertEqual(code, 2)
        code, _, _ = run_cli("call", *mock_command())
        self.assertEqual(code, 2)
        args_file = self.write("args.json", {"text": "from file"})
        code, out, _ = run_cli("call", *mock_command(), "echo", "--args", "@" + args_file)
        self.assertEqual(code, 0)
        self.assertIn("from file", out)

    def test_bench(self):
        code, out, _ = run_cli("bench", *mock_command(), "echo", "--args", '{"text": "x"}', "--iterations", "5",
                               "--warmup", "1")
        self.assertEqual(code, 0)
        for key in ("min_ms", "avg_ms", "p50_ms", "p95_ms", "max_ms", "distribution"):
            self.assertIn(key, out)
        code, data, _ = run_cli_json("bench", mock_target(), "add", "-a", '{"a":1,"b":2}', "-n", "7", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["iterations"], 7)
        self.assertEqual(data["success"], 7)
        self.assertEqual(len(data["latencies_ms"]), 7)
        for key in ("min_ms", "avg_ms", "p50_ms", "p95_ms", "max_ms"):
            self.assertIsInstance(data["stats"][key], float)
        code, data, _ = run_cli_json("bench", *mock_command(), "fail_tool", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(data["failed"], data["iterations"])
        code, _, _ = run_cli("bench", *mock_command(), "echo", "-n", "0")
        self.assertEqual(code, 2)

    def test_test_command(self):
        code, out, _ = run_cli("test", os.path.join(EXAMPLES, "mock_suite.yaml"))
        self.assertEqual(code, 0, out)
        self.assertIn("9 passed", out)
        junit = os.path.join(self.tmp, "reports", "out.xml")
        code, data, _ = run_cli_json("test", os.path.join(EXAMPLES, "mock_suite.json"), "--json", "--junit", junit)
        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        root = ET.parse(junit).getroot()
        self.assertEqual(root.find("testsuite").get("failures"), "0")

        failing = self.write("fail.json", suite([
            {"type": "call_tool", "tool": "echo", "arguments": {"text": "a"}, "expect": {"contains": "b"}}]))
        code, out, _ = run_cli("test", failing, "--junit", junit)
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out)
        self.assertEqual(ET.parse(junit).getroot().find("testsuite").get("failures"), "1")
        code, _, _ = run_cli("test", self.write("conn.json", suite([{"type": "ping"}], command=["/nonexistent/x"])))
        self.assertEqual(code, 2)
        code, _, _ = run_cli("test", os.path.join(self.tmp, "missing.yaml"))
        self.assertEqual(code, 2)
        code, _, _ = run_cli("test", self.write("bad.json", {"server": {}}))
        self.assertEqual(code, 2)

    def test_init(self):
        path = os.path.join(self.tmp, "mcp-tester.suite.yaml")
        code, out, _ = run_cli("init", path)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(path))
        load_suite_file(path)
        code, _, _ = run_cli("init", path)
        self.assertEqual(code, 2)
        code, _, _ = run_cli("init", path, "--force")
        self.assertEqual(code, 0)
        jpath = os.path.join(self.tmp, "suite.json")
        code, data, _ = run_cli_json("init", jpath, "--json")
        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        self.assertIn("tests", load_suite_file(jpath))

    def test_stdio_flag_and_dash_dash(self):
        code, data, _ = run_cli_json("inspect", "--stdio", "--json", mock_target())
        self.assertEqual(code, 0)
        code, data, _ = run_cli_json("inspect", "--json", "--", *mock_command())
        self.assertEqual(code, 0)


class CLIHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = mock_http_server.start_server()
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_http_commands(self):
        for path in ("mcp", "sse"):
            url = "http://127.0.0.1:%d/%s" % (self.port, path)
            code, data, _ = run_cli_json("inspect", url, "--json", "-H", "X-Test: 1")
            self.assertEqual(code, 0)
            self.assertIn("sessionId", data)
            code, data, _ = run_cli_json("call", url, "echo", "--args", '{"text": "web"}', "--json")
            self.assertEqual(code, 0)
            self.assertEqual(data["text"], "web")
            code, data, _ = run_cli_json("bench", url, "echo", "-a", '{"text": "web"}', "-n", "3", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(data["success"], 3)
            code, _, _ = run_cli("validate", url)
            self.assertEqual(code, 1)

    def test_http_connection_error(self):
        code, _, _ = run_cli("inspect", "http://127.0.0.1:9/mcp", "--timeout", "2")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
