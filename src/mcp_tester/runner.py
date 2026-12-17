"""Declarative test suite loader and runner."""
from __future__ import annotations

import json
import os
import re
import shlex
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

from . import minyaml
from .client import MCPClient
from .errors import MCPTesterError, ProtocolError, SuiteError, TransportError
from .validator import (
    Diagnostic,
    extract_text,
    has_errors,
    validate_initialize_result,
    validate_jsonrpc_response,
    validate_prompt_result,
    validate_prompts_list,
    validate_resource_result,
    validate_resources_list,
    validate_tool_arguments,
    validate_tool_result,
    validate_tools_list,
)

TEST_TYPES = ("handshake", "validate_schemas", "list_tools", "call_tool", "read_resource", "get_prompt", "ping",
              "list_resources", "list_prompts")

EXPECT_KEYS = {
    "protocol_version", "server_name", "tools_exist", "tools_absent", "resources_exist", "prompts_exist",
    "no_schema_errors", "max_schema_warnings", "is_error", "contains", "not_contains", "regex", "not_regex",
    "json_equals", "json_contains", "max_ms", "result_valid", "equals",
}


# ======================================================================
# loading
# ======================================================================
def load_suite_file(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        raise SuiteError("suite file not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise SuiteError("cannot read suite file %s: %s" % (path, exc))
    ext = os.path.splitext(path)[1].lower()
    data: Any
    if ext in (".yaml", ".yml"):
        try:
            data = minyaml.loads(text)
        except minyaml.YAMLError as exc:
            raise SuiteError("invalid YAML in %s: %s" % (path, exc))
    elif ext == ".json":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise SuiteError("invalid JSON in %s: %s" % (path, exc))
    else:
        # Unknown extension: try JSON first, then YAML.
        try:
            data = json.loads(text)
        except ValueError:
            try:
                data = minyaml.loads(text)
            except minyaml.YAMLError as exc:
                raise SuiteError("cannot parse suite %s as JSON or YAML: %s" % (path, exc))
    validate_suite(data)
    return data


def validate_suite(data: Any) -> None:
    if not isinstance(data, dict):
        raise SuiteError("suite must be a mapping with 'server' and 'tests'")
    server = data.get("server")
    if not isinstance(server, dict):
        raise SuiteError("suite is missing 'server' mapping")
    if "command" not in server and "url" not in server:
        raise SuiteError("server must define 'command' or 'url'")
    if "command" in server and not isinstance(server["command"], (str, list)):
        raise SuiteError("server.command must be a string or an array of strings")
    if "url" in server and not isinstance(server["url"], str):
        raise SuiteError("server.url must be a string")
    for key in ("env", "headers"):
        if key in server and server[key] is not None and not isinstance(server[key], dict):
            raise SuiteError("server.%s must be a mapping" % key)
    if "timeout" in server and server["timeout"] is not None and (
            isinstance(server["timeout"], bool) or not isinstance(server["timeout"], (int, float))):
        raise SuiteError("server.timeout must be a number")
    tests = data.get("tests")
    if not isinstance(tests, list):
        raise SuiteError("suite is missing 'tests' list")
    for i, t in enumerate(tests):
        if not isinstance(t, dict):
            raise SuiteError("tests[%d] must be a mapping" % i)
        ttype = t.get("type")
        if ttype not in TEST_TYPES:
            raise SuiteError("tests[%d]: unknown test type %r (expected one of %s)"
                             % (i, ttype, ", ".join(TEST_TYPES)))
        if ttype == "call_tool" and not isinstance(t.get("tool"), str):
            raise SuiteError("tests[%d]: call_tool requires 'tool'" % i)
        if ttype == "read_resource" and not isinstance(t.get("uri"), str):
            raise SuiteError("tests[%d]: read_resource requires 'uri'" % i)
        if ttype == "get_prompt" and not isinstance(t.get("prompt", t.get("name")), str):
            raise SuiteError("tests[%d]: get_prompt requires 'prompt'" % i)
        if "arguments" in t and t["arguments"] is not None and not isinstance(t["arguments"], dict):
            raise SuiteError("tests[%d]: arguments must be a mapping" % i)
        exp = t.get("expect", {})
        if exp is None:
            exp = {}
        if not isinstance(exp, dict):
            raise SuiteError("tests[%d]: expect must be a mapping" % i)
        unknown = sorted(set(exp) - EXPECT_KEYS)
        if unknown:
            raise SuiteError("tests[%d]: unknown expectation(s) %s (known: %s)"
                             % (i, ", ".join(unknown), ", ".join(sorted(EXPECT_KEYS))))


# ======================================================================
# results
# ======================================================================
@dataclass
class TestResult:
    name: str
    type: str
    status: str = "passed"  # passed | failed | error | skipped
    duration_ms: float = 0.0
    failures: List[str] = field(default_factory=list)
    diagnostics: List[Diagnostic] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "status": self.status,
            "duration_ms": round(self.duration_ms, 3),
            "failures": list(self.failures),
        }
        if self.diagnostics:
            d["diagnostics"] = [x.to_dict() for x in self.diagnostics]
        if self.details:
            d["details"] = self.details
        return d


@dataclass
class SuiteResult:
    suite: str
    target: str
    tests: List[TestResult] = field(default_factory=list)
    duration_ms: float = 0.0
    error: Optional[str] = None
    stderr: str = ""

    @property
    def passed(self) -> int:
        return sum(1 for t in self.tests if t.status == "passed")

    @property
    def failed(self) -> int:
        return sum(1 for t in self.tests if t.status == "failed")

    @property
    def errors(self) -> int:
        return sum(1 for t in self.tests if t.status == "error")

    @property
    def ok(self) -> bool:
        return self.error is None and self.failed == 0 and self.errors == 0

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "suite": self.suite,
            "target": self.target,
            "ok": self.ok,
            "summary": {
                "total": len(self.tests),
                "passed": self.passed,
                "failed": self.failed,
                "errors": self.errors,
            },
            "duration_ms": round(self.duration_ms, 3),
            "tests": [t.to_dict() for t in self.tests],
        }
        if self.error:
            d["error"] = self.error
        return d


# ======================================================================
# JSON path helpers
# ======================================================================
_PATH_TOKEN = re.compile(r"""\.([^.\[\]]+)|\[(\d+)\]|\['([^']+)'\]|\["([^"]+)"\]|([^.\[\]]+)""")


def parse_json_path(path: str) -> List[Union[str, int]]:
    p = path.strip()
    if p in ("", "$"):
        return []
    if p.startswith("$"):
        p = p[1:]
    tokens: List[Union[str, int]] = []
    pos = 0
    if p.startswith("."):
        pass
    while pos < len(p):
        m = _PATH_TOKEN.match(p, pos)
        if not m:
            raise SuiteError("invalid JSON path %r" % path)
        if m.group(1) is not None:
            tokens.append(m.group(1))
        elif m.group(2) is not None:
            tokens.append(int(m.group(2)))
        elif m.group(3) is not None:
            tokens.append(m.group(3))
        elif m.group(4) is not None:
            tokens.append(m.group(4))
        else:
            tokens.append(m.group(5))
        pos = m.end()
    return tokens


_MISSING = object()


def extract_path(data: Any, path: str) -> Any:
    cur = data
    for tok in parse_json_path(path):
        if isinstance(tok, int):
            if isinstance(cur, list) and -len(cur) <= tok < len(cur):
                cur = cur[tok]
            else:
                return _MISSING
        else:
            if isinstance(cur, dict) and tok in cur:
                cur = cur[tok]
            elif isinstance(cur, list) and tok.lstrip("-").isdigit() and -len(cur) <= int(tok) < len(cur):
                cur = cur[int(tok)]
            else:
                return _MISSING
    return cur


def json_contains(actual: Any, expected: Any) -> bool:
    """Subset comparison: dicts match if all expected keys match recursively; lists if every
    expected element is contained in some actual element; scalars by equality."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(k in actual and json_contains(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        return all(any(json_contains(a, e) for a in actual) for e in expected)
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    return actual == expected


def _as_list(v: Any) -> List[Any]:
    if v is None:
        return []
    return list(v) if isinstance(v, list) else [v]


def _short(v: Any, limit: int = 200) -> str:
    try:
        s = json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        s = repr(v)
    return s if len(s) <= limit else s[:limit] + "..."


# ======================================================================
# runner
# ======================================================================
class SuiteRunner:
    def __init__(self, suite: Dict[str, Any], suite_path: str = "<suite>", strict: bool = False) -> None:
        self.suite = suite
        self.suite_path = suite_path
        self.strict = strict
        self.base_dir = os.path.dirname(os.path.abspath(suite_path)) if suite_path != "<suite>" else os.getcwd()
        self.client: Optional[MCPClient] = None
        self._tools: Optional[List[Any]] = None
        self._resources: Optional[List[Any]] = None
        self._prompts: Optional[List[Any]] = None

    # ---------------------------------------------------------- connection
    def _make_client(self) -> Tuple[MCPClient, str]:
        server = self.suite["server"]
        timeout = float(server.get("timeout") or 30.0)
        if server.get("url"):
            url = server["url"]
            headers = {str(k): str(v) for k, v in (server.get("headers") or {}).items()}
            return MCPClient.for_target(url, timeout=timeout, headers=headers), url
        command = server["command"]
        if isinstance(command, str):
            argv = shlex.split(command)
        else:
            argv = [str(c) for c in command]
        # Resolve relative script paths against the suite directory for portability.
        resolved = []
        for i, a in enumerate(argv):
            cand = os.path.join(self.base_dir, a)
            if i > 0 and not os.path.isabs(a) and not os.path.exists(a) and os.path.exists(cand):
                resolved.append(cand)
            else:
                resolved.append(a)
        env = {str(k): str(v) for k, v in (server.get("env") or {}).items()}
        cwd = server.get("cwd")
        if cwd and not os.path.isabs(cwd):
            cwd = os.path.join(self.base_dir, cwd)
        return MCPClient.for_target(resolved, timeout=timeout, env=env or None, cwd=cwd, stdio=True), " ".join(argv)

    # ------------------------------------------------------------- helpers
    def tools(self) -> List[Any]:
        assert self.client is not None
        if self._tools is None:
            self._tools = self.client.list_tools()
        return self._tools

    def find_tool(self, name: str) -> Optional[Dict[str, Any]]:
        for t in self.tools() or []:
            if isinstance(t, dict) and t.get("name") == name:
                return t
        return None

    # ---------------------------------------------------------------- run
    def run(self) -> SuiteResult:
        start = time.perf_counter()
        result = SuiteResult(suite=self.suite.get("name") or os.path.basename(self.suite_path), target="")
        try:
            client, target = self._make_client()
        except TransportError as exc:
            result.error = str(exc)
            return result
        result.target = target
        self.client = client
        try:
            try:
                client.start()
                client.initialize()
            except TransportError as exc:
                result.error = "connection failed: %s" % exc
                result.stderr = getattr(exc, "stderr", "") or client.stderr_text
                return result
            except ProtocolError as exc:
                result.error = "handshake failed: %s" % exc
                result.stderr = client.stderr_text
                return result
            for i, spec in enumerate(self.suite["tests"]):
                result.tests.append(self._run_one(i, spec))
        finally:
            result.stderr = client.stderr_text
            client.close()
            result.duration_ms = (time.perf_counter() - start) * 1000.0
        return result

    def _run_one(self, index: int, spec: Dict[str, Any]) -> TestResult:
        ttype = spec["type"]
        tr = TestResult(name=str(spec.get("name") or "%s #%d" % (ttype, index + 1)), type=ttype)
        expect = spec.get("expect") or {}
        start = time.perf_counter()
        try:
            handler = getattr(self, "_t_" + ttype)
            handler(spec, expect, tr)
        except (TransportError,) as exc:
            tr.status = "error"
            tr.failures.append("transport error: %s" % exc)
        except ProtocolError as exc:
            tr.status = "failed"
            tr.failures.append(str(exc))
        except (SuiteError, re.error) as exc:
            tr.status = "error"
            tr.failures.append(str(exc))
        except MCPTesterError as exc:
            tr.status = "error"
            tr.failures.append(str(exc))
        tr.duration_ms = (time.perf_counter() - start) * 1000.0
        if tr.status == "passed" and tr.failures:
            tr.status = "failed"
        if spec.get("skip"):
            tr.status = "skipped"
        return tr

    # ---------------------------------------------------------- assertions
    def _check_common(self, expect: Dict[str, Any], tr: TestResult, text: Optional[str],
                      elapsed_ms: Optional[float], json_source: Any = None) -> None:
        for needle in _as_list(expect.get("contains")):
            if text is None or str(needle) not in text:
                tr.failures.append("expected output to contain %r, got %r" % (needle, (text or "")[:200]))
        for needle in _as_list(expect.get("not_contains")):
            if text is not None and str(needle) in text:
                tr.failures.append("expected output not to contain %r" % needle)
        for pattern in _as_list(expect.get("regex")):
            if text is None or re.search(str(pattern), text) is None:
                tr.failures.append("expected output to match regex %r, got %r" % (pattern, (text or "")[:200]))
        for pattern in _as_list(expect.get("not_regex")):
            if text is not None and re.search(str(pattern), text) is not None:
                tr.failures.append("expected output not to match regex %r" % pattern)
        if "max_ms" in expect and elapsed_ms is not None:
            limit = float(expect["max_ms"])
            if elapsed_ms > limit:
                tr.failures.append("took %.1f ms, exceeding max_ms %.1f" % (elapsed_ms, limit))
        if "json_equals" in expect or "json_contains" in expect or "equals" in expect:
            doc = json_source
            if doc is None and text is not None:
                try:
                    doc = json.loads(text)
                except ValueError:
                    tr.failures.append("output is not valid JSON: %r" % text[:200])
                    return
            if "equals" in expect and doc != expect["equals"]:
                tr.failures.append("expected JSON %s, got %s" % (_short(expect["equals"]), _short(doc)))
            for spec in _as_list(expect.get("json_equals")):
                self._json_assert(doc, spec, tr, contains=False)
            for spec in _as_list(expect.get("json_contains")):
                self._json_assert(doc, spec, tr, contains=True)

    def _json_assert(self, doc: Any, spec: Any, tr: TestResult, contains: bool) -> None:
        label = "json_contains" if contains else "json_equals"
        if isinstance(spec, dict) and "value" in spec:
            path = str(spec.get("path", "$"))
            expected = spec["value"]
        elif isinstance(spec, dict) and "path" in spec:
            path = str(spec["path"])
            expected = {k: v for k, v in spec.items() if k != "path"}
        else:
            path, expected = "$", spec
        actual = extract_path(doc, path)
        if actual is _MISSING:
            tr.failures.append("%s: path %r not found in %s" % (label, path, _short(doc)))
            return
        if contains:
            if not json_contains(actual, expected):
                tr.failures.append("%s: %s at %r does not contain %s" % (label, _short(actual), path, _short(expected)))
        elif actual != expected or (isinstance(actual, bool) != isinstance(expected, bool)):
            tr.failures.append("%s: expected %s at %r, got %s" % (label, _short(expected), path, _short(actual)))

    def _check_names(self, expect: Dict[str, Any], tr: TestResult, items: Any, key: str, label: str) -> None:
        names = [x.get(key) for x in items] if isinstance(items, list) else []
        for n in _as_list(expect.get(label + "_exist")):
            if n not in names:
                tr.failures.append("expected %s %r to exist; available: %s" % (label[:-1], n, ", ".join(map(str, names))))
        if label == "tools":
            for n in _as_list(expect.get("tools_absent")):
                if n in names:
                    tr.failures.append("expected tool %r to be absent" % n)

    # --------------------------------------------------------- test types
    def _t_handshake(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        raw = self.client.initialize_response
        init = self.client.initialize_result or {}
        diags: List[Diagnostic] = []
        if raw is not None:
            diags += validate_jsonrpc_response(raw.message, "initialize.response")
            tr.details["elapsed_ms"] = round(raw.elapsed_ms, 3)
        diags += validate_initialize_result(init)
        tr.diagnostics = diags
        for d in diags:
            if d.level == "error" or (self.strict and d.level == "warning"):
                tr.failures.append(d.format().replace("\n", " "))
        if "protocol_version" in expect and init.get("protocolVersion") != expect["protocol_version"]:
            tr.failures.append("expected protocolVersion %r, got %r" % (expect["protocol_version"],
                                                                        init.get("protocolVersion")))
        if "server_name" in expect and (init.get("serverInfo") or {}).get("name") != expect["server_name"]:
            tr.failures.append("expected server name %r, got %r" % (expect["server_name"],
                                                                   (init.get("serverInfo") or {}).get("name")))
        tr.details["protocolVersion"] = init.get("protocolVersion")
        tr.details["serverInfo"] = init.get("serverInfo")
        self._check_common(expect, tr, None, raw.elapsed_ms if raw else None)

    def _t_ping(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        self.client.ping()
        self._check_common(expect, tr, None, self.client.last_elapsed_ms())

    def _schema_diags(self) -> List[Diagnostic]:
        assert self.client is not None
        caps = self.client.capabilities()
        diags: List[Diagnostic] = []
        raw = self.client.initialize_response
        if raw is not None:
            diags += validate_jsonrpc_response(raw.message, "initialize.response")
        diags += validate_initialize_result(self.client.initialize_result)
        if "tools" in caps or not caps:
            diags += validate_tools_list(self.tools())
        if "resources" in caps:
            if self._resources is None:
                self._resources = self.client.list_resources()
            diags += validate_resources_list(self._resources)
        if "prompts" in caps:
            if self._prompts is None:
                self._prompts = self.client.list_prompts()
            diags += validate_prompts_list(self._prompts)
        return diags

    def _t_validate_schemas(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        diags = self._schema_diags()
        tr.diagnostics = diags
        errors = [d for d in diags if d.level == "error"]
        warnings = [d for d in diags if d.level == "warning"]
        tr.details["errors"] = len(errors)
        tr.details["warnings"] = len(warnings)
        require_clean = expect.get("no_schema_errors", True)
        if require_clean and errors:
            for d in errors:
                tr.failures.append(d.format().replace("\n", " "))
        if "max_schema_warnings" in expect and len(warnings) > int(expect["max_schema_warnings"]):
            tr.failures.append("found %d schema warnings, exceeding max_schema_warnings %s"
                               % (len(warnings), expect["max_schema_warnings"]))
            for d in warnings:
                tr.failures.append(d.format().replace("\n", " "))
        if self.strict and warnings and "max_schema_warnings" not in expect:
            for d in warnings:
                tr.failures.append(d.format().replace("\n", " "))
        self._check_common(expect, tr, None, None)

    def _t_list_tools(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        self._tools = self.client.list_tools()
        elapsed = self.client.last_elapsed_ms()
        tools = self._tools
        tr.details["tools"] = [t.get("name") for t in tools] if isinstance(tools, list) else tools
        self._check_names(expect, tr, tools, "name", "tools")
        if expect.get("no_schema_errors"):
            for d in validate_tools_list(tools):
                if d.level == "error":
                    tr.failures.append(d.format().replace("\n", " "))
        self._check_common(expect, tr, None, elapsed)

    def _t_list_resources(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        self._resources = self.client.list_resources()
        self._check_names(expect, tr, self._resources, "uri", "resources")
        self._check_common(expect, tr, None, self.client.last_elapsed_ms())

    def _t_list_prompts(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        self._prompts = self.client.list_prompts()
        self._check_names(expect, tr, self._prompts, "name", "prompts")
        self._check_common(expect, tr, None, self.client.last_elapsed_ms())

    def _t_call_tool(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        name = spec["tool"]
        args = spec.get("arguments") or {}
        tool = None
        try:
            tool = self.find_tool(name)
        except ProtocolError:
            tool = None
        if tool is None and ("tools_exist" in expect):
            tr.failures.append("tool %r not found" % name)
        if spec.get("validate_args") and tool is not None:
            for d in validate_tool_arguments(args, tool.get("inputSchema")):
                if d.level == "error":
                    tr.failures.append("argument validation: " + d.format().replace("\n", " "))
            if tr.failures:
                return
        raw = self.client.request_raw("tools/call", {"name": name, "arguments": args})
        elapsed = raw.elapsed_ms
        tr.details["elapsed_ms"] = round(elapsed, 3)
        for d in validate_jsonrpc_response(raw.message, "tools/call.response"):
            if d.level == "error":
                tr.failures.append(d.format().replace("\n", " "))
        if raw.error is not None:
            tr.failures.append("tools/call returned JSON-RPC error: %s (code %s)"
                               % (raw.error.get("message"), raw.error.get("code")))
            return
        result = raw.result
        is_error = bool(result.get("isError", False)) if isinstance(result, dict) else False
        tr.details["isError"] = is_error
        text = extract_text(result)
        tr.details["text"] = text[:2000]
        if "is_error" in expect:
            if is_error != bool(expect["is_error"]):
                tr.failures.append("expected isError=%s, got isError=%s%s"
                                   % (bool(expect["is_error"]), is_error, (" (%s)" % text[:200]) if text else ""))
        elif is_error and not spec.get("allow_error"):
            tr.failures.append("tool returned isError=true: %s" % text[:200])
        if expect.get("result_valid", True):
            diags = validate_tool_result(result, "result", tool.get("outputSchema") if tool else None)
            tr.diagnostics = diags
            for d in diags:
                if d.level == "error":
                    tr.failures.append(d.format().replace("\n", " "))
        json_source = None
        if isinstance(result, dict) and isinstance(result.get("structuredContent"), dict) \
                and spec.get("json_source") == "structuredContent":
            json_source = result["structuredContent"]
        self._check_common(expect, tr, text, elapsed, json_source)

    def _t_read_resource(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        raw = self.client.request_raw("resources/read", {"uri": spec["uri"]})
        tr.details["elapsed_ms"] = round(raw.elapsed_ms, 3)
        if raw.error is not None:
            tr.failures.append("resources/read returned JSON-RPC error: %s (code %s)"
                               % (raw.error.get("message"), raw.error.get("code")))
            return
        diags = validate_resource_result(raw.result)
        tr.diagnostics = diags
        if expect.get("result_valid", True):
            for d in diags:
                if d.level == "error":
                    tr.failures.append(d.format().replace("\n", " "))
        text = extract_text(raw.result)
        tr.details["text"] = text[:2000]
        self._check_common(expect, tr, text, raw.elapsed_ms)

    def _t_get_prompt(self, spec: Dict[str, Any], expect: Dict[str, Any], tr: TestResult) -> None:
        assert self.client is not None
        name = spec.get("prompt", spec.get("name"))
        params: Dict[str, Any] = {"name": name}
        if spec.get("arguments"):
            params["arguments"] = spec["arguments"]
        raw = self.client.request_raw("prompts/get", params)
        tr.details["elapsed_ms"] = round(raw.elapsed_ms, 3)
        if raw.error is not None:
            tr.failures.append("prompts/get returned JSON-RPC error: %s (code %s)"
                               % (raw.error.get("message"), raw.error.get("code")))
            return
        diags = validate_prompt_result(raw.result)
        tr.diagnostics = diags
        if expect.get("result_valid", True):
            for d in diags:
                if d.level == "error":
                    tr.failures.append(d.format().replace("\n", " "))
        text = extract_text(raw.result)
        tr.details["text"] = text[:2000]
        self._check_common(expect, tr, text, raw.elapsed_ms)


def run_suite_file(path: str, strict: bool = False) -> SuiteResult:
    suite = load_suite_file(path)
    return SuiteRunner(suite, path, strict=strict).run()


# ======================================================================
# reports
# ======================================================================
def format_suite_text(result: SuiteResult, color: bool = False) -> str:
    def paint(s: str, code: str) -> str:
        return "\033[%sm%s\033[0m" % (code, s) if color else s

    lines = ["Suite: %s  (target: %s)" % (result.suite, result.target)]
    if result.error:
        lines.append(paint("CONNECTION ERROR: %s" % result.error, "31"))
        if result.stderr.strip():
            lines.append("server stderr:")
            lines.extend("  " + ln for ln in result.stderr.rstrip().splitlines()[-20:])
        return "\n".join(lines)
    marks = {"passed": ("PASS", "32"), "failed": ("FAIL", "31"), "error": ("ERROR", "31"), "skipped": ("SKIP", "33")}
    for t in result.tests:
        mark, code = marks.get(t.status, (t.status.upper(), "0"))
        lines.append("  [%s] %s (%s, %.1f ms)" % (paint(mark, code), t.name, t.type, t.duration_ms))
        for f in t.failures:
            lines.append("         - %s" % f)
    summary = "%d passed, %d failed, %d errors, %d total in %.1f ms" % (
        result.passed, result.failed, result.errors, len(result.tests), result.duration_ms)
    lines.append("")
    lines.append(paint(summary, "32" if result.ok else "31"))
    return "\n".join(lines)


def suite_to_junit(result: SuiteResult) -> str:
    suite = ET.Element("testsuite", {
        "name": result.suite,
        "tests": str(len(result.tests) if not result.error else 1),
        "failures": str(result.failed),
        "errors": str(result.errors + (1 if result.error else 0)),
        "time": "%.3f" % (result.duration_ms / 1000.0),
    })
    if result.error:
        tc = ET.SubElement(suite, "testcase", {"name": "connect", "classname": result.suite, "time": "0"})
        err = ET.SubElement(tc, "error", {"message": result.error})
        err.text = result.stderr
    for t in result.tests:
        tc = ET.SubElement(suite, "testcase", {
            "name": t.name, "classname": "%s.%s" % (result.suite, t.type), "time": "%.3f" % (t.duration_ms / 1000.0)})
        if t.status == "failed":
            f = ET.SubElement(tc, "failure", {"message": t.failures[0] if t.failures else "failed"})
            f.text = "\n".join(t.failures)
        elif t.status == "error":
            e = ET.SubElement(tc, "error", {"message": t.failures[0] if t.failures else "error"})
            e.text = "\n".join(t.failures)
        elif t.status == "skipped":
            ET.SubElement(tc, "skipped")
        if t.details:
            out = ET.SubElement(tc, "system-out")
            out.text = json.dumps(t.details, ensure_ascii=False, indent=2)
    root = ET.Element("testsuites")
    root.append(suite)
    try:
        ET.indent(root)  # Python 3.9+
    except AttributeError:  # pragma: no cover
        pass
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def write_junit(result: SuiteResult, path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(suite_to_junit(result))
