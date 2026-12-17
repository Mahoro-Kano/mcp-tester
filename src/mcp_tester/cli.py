"""Command-line interface for mcp-tester."""
from __future__ import annotations

import argparse
import json
import shlex
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import __version__
from .bench import format_benchmark, run_benchmark
from .client import MCPClient
from .errors import MCPTesterError, ProtocolError, SuiteError, TransportError
from .runner import format_suite_text, run_suite_file, write_junit
from .validator import (
    Diagnostic,
    extract_text,
    has_errors,
    sort_diagnostics,
    summarize,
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

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

EXAMPLE_SUITE_YAML = """# mcp-tester example suite
# Run with: mcp-tester test mcp-tester.suite.yaml
name: example suite

server:
  # Use either a stdio command (string or array) or an HTTP url.
  command: [python3, server.py]
  # url: http://127.0.0.1:8000/mcp
  # env:
  #   LOG_LEVEL: debug
  # headers:
  #   Authorization: "Bearer <token>"
  timeout: 30

tests:
  - name: handshake succeeds
    type: handshake
    expect:
      max_ms: 5000

  - name: schemas are valid
    type: validate_schemas
    expect:
      no_schema_errors: true

  - name: echo tool exists
    type: list_tools
    expect:
      tools_exist: [echo]

  - name: echo returns the input
    type: call_tool
    tool: echo
    arguments:
      text: hello
    expect:
      is_error: false
      contains: hello
      not_contains: error
      regex: "^h.*o$"
      max_ms: 2000

  # - name: read a resource
  #   type: read_resource
  #   uri: file:///readme.txt
  #   expect:
  #     contains: hello
  #
  # - name: get a prompt
  #   type: get_prompt
  #   prompt: greet
  #   arguments:
  #     name: world
  #   expect:
  #     contains: world
"""

EXAMPLE_SUITE_JSON = {
    "name": "example suite",
    "server": {"command": ["python3", "server.py"], "timeout": 30},
    "tests": [
        {"name": "handshake succeeds", "type": "handshake", "expect": {"max_ms": 5000}},
        {"name": "schemas are valid", "type": "validate_schemas", "expect": {"no_schema_errors": True}},
        {"name": "echo tool exists", "type": "list_tools", "expect": {"tools_exist": ["echo"]}},
        {
            "name": "echo returns the input",
            "type": "call_tool",
            "tool": "echo",
            "arguments": {"text": "hello"},
            "expect": {"is_error": False, "contains": "hello", "not_contains": "error", "regex": "^h.*o$",
                       "max_ms": 2000},
        },
    ],
}


# ======================================================================
# helpers
# ======================================================================
def _use_color(stream: Any) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return hasattr(stream, "isatty") and stream.isatty()


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _err(msg: str) -> None:
    print("mcp-tester: error: %s" % msg, file=sys.stderr)


def parse_target(args: argparse.Namespace) -> Tuple[Any, bool]:
    """Return (target, is_stdio)."""
    raw = args.target
    parts = [raw] if isinstance(raw, str) else list(raw or [])
    stdio_flag = bool(getattr(args, "stdio", False))
    if not parts:
        raise SuiteError("missing target: pass a server command or an http(s):// URL")
    if len(parts) == 1:
        if not stdio_flag and parts[0].startswith(("http://", "https://")):
            return parts[0], False
        return parts[0], True
    return parts, True


def _parse_kv(items: Optional[List[str]], sep: str, what: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for item in items or []:
        if sep not in item:
            raise SuiteError("invalid %s %r, expected KEY%sVALUE" % (what, item, sep))
        k, v = item.split(sep, 1)
        out[k.strip()] = v.strip() if sep == ":" else v
    return out


def make_client(args: argparse.Namespace) -> MCPClient:
    target, stdio = parse_target(args)
    timeout = float(getattr(args, "timeout", None) or 30.0)
    env = _parse_kv(getattr(args, "env", None), "=", "--env")
    headers = _parse_kv(getattr(args, "header", None), ":", "--header")
    return MCPClient.for_target(target, timeout=timeout, env=env or None, headers=headers or None, stdio=stdio)


def target_label(args: argparse.Namespace) -> str:
    target, _ = parse_target(args)
    return target if isinstance(target, str) else shlex.join(target)


def parse_args_json(text: Optional[str]) -> Dict[str, Any]:
    if text is None or text == "":
        return {}
    if text.startswith("@"):
        try:
            with open(text[1:], "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise SuiteError("cannot read arguments file: %s" % exc)
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise SuiteError("--args must be a JSON object: %s" % exc)
    if not isinstance(value, dict):
        raise SuiteError("--args must be a JSON object")
    return value


def collect_server_info(client: MCPClient) -> Dict[str, Any]:
    """Initialize and list tools/resources/prompts, collecting diagnostics."""
    diags: List[Diagnostic] = []
    info: Dict[str, Any] = {"timings_ms": {}}
    init = client.initialize()
    raw = client.initialize_response
    if raw is not None:
        diags += validate_jsonrpc_response(raw.message, "initialize.response")
        info["timings_ms"]["initialize"] = round(raw.elapsed_ms, 3)
    diags += validate_initialize_result(init)
    init_obj = init if isinstance(init, dict) else {}
    info["protocolVersion"] = init_obj.get("protocolVersion")
    info["serverInfo"] = init_obj.get("serverInfo")
    info["capabilities"] = init_obj.get("capabilities")
    if "instructions" in init_obj:
        info["instructions"] = init_obj.get("instructions")
    caps = client.capabilities()

    def safe_list(kind: str, fn: Any, checker: Any) -> Any:
        try:
            items = fn()
        except ProtocolError as exc:
            diags.append(Diagnostic("error", kind + "/list", str(exc),
                                    "Make sure the server implements %s/list as advertised." % kind,
                                    "list.failed"))
            return None
        info["timings_ms"][kind + "/list"] = round(client.last_elapsed_ms(), 3)
        diags.extend(checker(items))
        return items

    info["tools"] = safe_list("tools", client.list_tools, validate_tools_list) if ("tools" in caps or not caps) else None
    info["resources"] = safe_list("resources", client.list_resources, validate_resources_list) \
        if "resources" in caps else None
    info["prompts"] = safe_list("prompts", client.list_prompts, validate_prompts_list) if "prompts" in caps else None
    info["_diagnostics"] = diags
    return info


def _diag_lines(diags: List[Diagnostic]) -> List[str]:
    return [d.format() for d in sort_diagnostics(diags)]


def _transport_failure(exc: TransportError, client: Optional[MCPClient], as_json: bool) -> int:
    stderr = getattr(exc, "stderr", "") or (client.stderr_text if client else "")
    if as_json:
        _print_json({"ok": False, "error": str(exc), "server_stderr": stderr})
    else:
        _err(str(exc))
        if stderr.strip():
            print("--- server stderr ---", file=sys.stderr)
            print(stderr.rstrip(), file=sys.stderr)
    return EXIT_USAGE


# ======================================================================
# commands
# ======================================================================
def cmd_inspect(args: argparse.Namespace) -> int:
    client = make_client(args)
    try:
        client.start()
        info = collect_server_info(client)
        session_id = client.session_id
    except TransportError as exc:
        return _transport_failure(exc, client, args.json)
    except ProtocolError as exc:
        if args.json:
            _print_json({"ok": False, "error": str(exc)})
        else:
            _err(str(exc))
        return EXIT_FAILED
    finally:
        client.close()
    diags: List[Diagnostic] = info.pop("_diagnostics")
    counts = summarize(diags)
    info["diagnostics"] = [d.to_dict() for d in sort_diagnostics(diags)]
    info["summary"] = counts
    info["target"] = target_label(args)
    if session_id:
        info["sessionId"] = session_id
    if args.json:
        _print_json(info)
        return EXIT_OK
    si = info.get("serverInfo") or {}
    print("Target:           %s" % info["target"])
    print("Protocol version: %s" % info.get("protocolVersion"))
    if isinstance(si, dict):
        print("Server:           %s %s" % (si.get("name"), si.get("version", "")))
        if si.get("title"):
            print("Title:            %s" % si.get("title"))
    print("Capabilities:     %s" % json.dumps(info.get("capabilities"), ensure_ascii=False))
    if info.get("instructions"):
        print("Instructions:     %s" % info["instructions"])
    tools = info.get("tools")
    if isinstance(tools, list):
        print("\nTools (%d):" % len(tools))
        for t in tools:
            if not isinstance(t, dict):
                continue
            schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            req = schema.get("required") if isinstance(schema.get("required"), list) else []
            sig = ", ".join(("%s*" % p) if p in req else p for p in props)
            desc = (t.get("description") or "").strip().splitlines()
            print("  - %s(%s)%s" % (t.get("name"), sig, ("  - " + desc[0]) if desc else ""))
    resources = info.get("resources")
    if isinstance(resources, list):
        print("\nResources (%d):" % len(resources))
        for r in resources:
            if isinstance(r, dict):
                print("  - %s  <%s>%s" % (r.get("name"), r.get("uri"),
                                          ("  - " + r["description"]) if r.get("description") else ""))
    prompts = info.get("prompts")
    if isinstance(prompts, list):
        print("\nPrompts (%d):" % len(prompts))
        for p in prompts:
            if isinstance(p, dict):
                pargs = ", ".join(a.get("name", "?") for a in p.get("arguments") or [] if isinstance(a, dict))
                print("  - %s(%s)%s" % (p.get("name"), pargs,
                                        ("  - " + p["description"]) if p.get("description") else ""))
    print("\nTimings: " + ", ".join("%s %.1f ms" % (k, v) for k, v in info["timings_ms"].items()))
    print("Validation: %d error(s), %d warning(s), %d info" % (counts["error"], counts["warning"], counts["info"]))
    for line in _diag_lines(diags):
        print("  " + line.replace("\n", "\n  "))
    return EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    client = make_client(args)
    try:
        client.start()
        info = collect_server_info(client)
        session_id = client.session_id
    except TransportError as exc:
        return _transport_failure(exc, client, args.json)
    except ProtocolError as exc:
        if args.json:
            _print_json({"ok": False, "error": str(exc)})
        else:
            _err(str(exc))
        return EXIT_FAILED
    finally:
        client.close()
    diags: List[Diagnostic] = sort_diagnostics(info.pop("_diagnostics"))
    counts = summarize(diags)
    failed = has_errors(diags, strict=args.strict)
    tools = info.get("tools")
    if args.json:
        _print_json({
            "ok": not failed,
            "strict": bool(args.strict),
            "target": target_label(args),
            "protocolVersion": info.get("protocolVersion"),
            "serverInfo": info.get("serverInfo"),
            "tools_checked": len(tools) if isinstance(tools, list) else 0,
            "summary": counts,
            "diagnostics": [d.to_dict() for d in diags],
        })
    else:
        print("Validating %s" % target_label(args))
        print("Checked: initialize, tools/list%s%s (%d tools)" % (
            ", resources/list" if info.get("resources") is not None else "",
            ", prompts/list" if info.get("prompts") is not None else "",
            len(tools) if isinstance(tools, list) else 0))
        for line in _diag_lines(diags):
            print("  " + line.replace("\n", "\n  "))
        verdict = "FAILED" if failed else "PASSED"
        print("Result: %s - %d error(s), %d warning(s), %d info%s" % (
            verdict, counts["error"], counts["warning"], counts["info"], " (strict)" if args.strict else ""))
    return EXIT_FAILED if failed else EXIT_OK


def cmd_call(args: argparse.Namespace) -> int:
    arguments = parse_args_json(args.args)
    client = make_client(args)
    try:
        client.start()
        client.initialize()
        tool = None
        try:
            for t in client.list_tools() or []:
                if isinstance(t, dict) and t.get("name") == args.tool_name:
                    tool = t
                    break
        except ProtocolError:
            tool = None
        arg_diags: List[Diagnostic] = []
        if tool is not None:
            arg_diags = validate_tool_arguments(arguments, tool.get("inputSchema"))
        if args.validate_args:
            if tool is None:
                arg_diags.append(Diagnostic("error", "tool", "tool %r not found on server" % args.tool_name,
                                            "Run 'mcp-tester inspect' to list tools.", "call.unknown_tool"))
            if has_errors(arg_diags):
                if args.json:
                    _print_json({"ok": False, "tool": args.tool_name, "arguments": arguments,
                                 "argument_diagnostics": [d.to_dict() for d in arg_diags]})
                else:
                    print("Argument validation failed for %r:" % args.tool_name)
                    for line in _diag_lines(arg_diags):
                        print("  " + line.replace("\n", "\n  "))
                return EXIT_FAILED
        raw = client.request_raw("tools/call", {"name": args.tool_name, "arguments": arguments})
    except TransportError as exc:
        return _transport_failure(exc, client, args.json)
    except ProtocolError as exc:
        _err(str(exc))
        return EXIT_FAILED
    finally:
        client.close()
    elapsed = raw.elapsed_ms
    if raw.error is not None:
        if args.json:
            _print_json({"ok": False, "tool": args.tool_name, "elapsed_ms": round(elapsed, 3),
                         "error": raw.error, "response": raw.message})
        else:
            print("JSON-RPC error calling %r: %s (code %s)" % (args.tool_name, raw.error.get("message"),
                                                             raw.error.get("code")))
            if raw.error.get("data") is not None:
                print("data: %s" % json.dumps(raw.error.get("data"), ensure_ascii=False))
        return EXIT_FAILED
    result = raw.result
    result_diags = validate_jsonrpc_response(raw.message, "tools/call.response")
    result_diags += validate_tool_result(result, "result", tool.get("outputSchema") if tool else None)
    is_error = bool(result.get("isError", False)) if isinstance(result, dict) else False
    ok = not is_error and not has_errors(result_diags)
    if args.json:
        _print_json({
            "ok": ok,
            "tool": args.tool_name,
            "arguments": arguments,
            "elapsed_ms": round(elapsed, 3),
            "isError": is_error,
            "result": result,
            "text": extract_text(result),
            "argument_diagnostics": [d.to_dict() for d in arg_diags],
            "result_diagnostics": [d.to_dict() for d in result_diags],
        })
    else:
        print("Tool:    %s" % args.tool_name)
        print("Elapsed: %.2f ms" % elapsed)
        print("isError: %s" % json.dumps(is_error))
        print("Content:")
        text = extract_text(result)
        if text:
            for line in text.splitlines() or [""]:
                print("  " + line)
        if isinstance(result, dict):
            for block in result.get("content") or []:
                if isinstance(block, dict) and block.get("type") not in ("text", None) \
                        and not isinstance(block.get("resource"), dict):
                    print("  <%s content: %s>" % (block.get("type"), block.get("mimeType", "")))
            if "structuredContent" in result:
                print("Structured content:")
                print("  " + json.dumps(result["structuredContent"], ensure_ascii=False, indent=2).replace("\n", "\n  "))
        if arg_diags:
            print("Argument diagnostics:")
            for line in _diag_lines(arg_diags):
                print("  " + line.replace("\n", "\n  "))
        if result_diags:
            print("Result diagnostics:")
            for line in _diag_lines(result_diags):
                print("  " + line.replace("\n", "\n  "))
    return EXIT_OK if ok else EXIT_FAILED


def cmd_bench(args: argparse.Namespace) -> int:
    arguments = parse_args_json(args.args)
    if args.iterations < 1 or args.warmup < 0:
        raise SuiteError("--iterations must be >= 1 and --warmup must be >= 0")
    client = make_client(args)
    try:
        client.start()
        client.initialize()
        report = run_benchmark(client, args.tool_name, arguments, iterations=args.iterations, warmup=args.warmup)
    except TransportError as exc:
        return _transport_failure(exc, client, args.json)
    except ProtocolError as exc:
        _err(str(exc))
        return EXIT_FAILED
    finally:
        client.close()
    report["target"] = target_label(args)
    if args.json:
        _print_json(report)
    else:
        print(format_benchmark(report))
    if report["success"] == 0:
        return EXIT_FAILED
    return EXIT_OK


def cmd_test(args: argparse.Namespace) -> int:
    try:
        result = run_suite_file(args.suite_file, strict=args.strict)
    except SuiteError as exc:
        if args.json:
            _print_json({"ok": False, "error": str(exc)})
        else:
            _err(str(exc))
        return EXIT_USAGE
    if args.junit:
        try:
            write_junit(result, args.junit)
        except OSError as exc:
            _err("cannot write JUnit report: %s" % exc)
            return EXIT_USAGE
    if args.json:
        _print_json(result.to_dict())
    else:
        print(format_suite_text(result, color=_use_color(sys.stdout)))
        if args.junit:
            print("JUnit report written to %s" % args.junit)
    if result.error:
        if not args.json and result.stderr.strip():
            pass
        return EXIT_USAGE
    return EXIT_OK if result.ok else EXIT_FAILED


def cmd_init(args: argparse.Namespace) -> int:
    path = args.output_path or "mcp-tester.suite.yaml"
    if os.path.exists(path) and not args.force:
        msg = "%s already exists (use --force to overwrite)" % path
        if args.json:
            _print_json({"ok": False, "error": msg})
        else:
            _err(msg)
        return EXIT_USAGE
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        content = json.dumps(EXAMPLE_SUITE_JSON, indent=2) + "\n"
    else:
        content = EXAMPLE_SUITE_YAML
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
    except OSError as exc:
        _err("cannot write %s: %s" % (path, exc))
        return EXIT_USAGE
    if args.json:
        _print_json({"ok": True, "created": path})
    else:
        print("Created example suite: %s" % path)
        print("Edit the 'server' section, then run: mcp-tester test %s" % path)
    return EXIT_OK


# ======================================================================
# argument parsing
# ======================================================================
class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # exit code 2 is argparse default; keep message tidy
        self.print_usage(sys.stderr)
        _err(message)
        sys.exit(EXIT_USAGE)


def _add_target_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("target", nargs="*", help="server command (stdio) or http(s):// URL; put server "
                   "arguments starting with '-' after '--'")
    p.add_argument("--stdio", action="store_true", help="force stdio transport even if target looks like a URL")
    p.add_argument("--timeout", "-t", type=float, default=30.0, metavar="SECONDS",
                   help="per-request timeout in seconds (default: 30)")
    p.add_argument("--env", action="append", metavar="KEY=VALUE", help="environment variable for stdio server")
    p.add_argument("--header", "-H", action="append", metavar="'KEY: VALUE'", help="extra HTTP header")
    p.add_argument("--json", action="store_true", help="output machine-readable JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="mcp-tester",
        description="Command-line debugging, schema validation and automated testing for MCP servers.",
        epilog="Examples:\n"
               "  mcp-tester inspect python3 server.py\n"
               "  mcp-tester validate http://127.0.0.1:8000/mcp --strict\n"
               "  mcp-tester call 'python3 server.py' echo --args '{\"text\": \"hi\"}'\n"
               "  mcp-tester bench python3 server.py echo --iterations 50 --warmup 5\n"
               "  mcp-tester test suite.yaml --junit report.xml\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version="mcp-tester %s" % __version__)
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p = sub.add_parser("inspect", help="connect and show protocol version, server info, capabilities and listings")
    _add_target_options(p)
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("validate", help="validate protocol responses and all tool schemas")
    _add_target_options(p)
    p.add_argument("--strict", action="store_true", help="treat warnings as failures")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("call", help="call a tool and show its result, timing and validation")
    _add_target_options(p)
    p.add_argument("--args", "-a", metavar="JSON", help="tool arguments as a JSON object (or @file.json)")
    p.add_argument("--validate-args", action="store_true", help="validate arguments against inputSchema first")
    p.set_defaults(func=cmd_call)

    p = sub.add_parser("bench", help="benchmark tool call latency (min/avg/p50/p95/max)")
    _add_target_options(p)
    p.add_argument("--args", "-a", metavar="JSON", help="tool arguments as a JSON object (or @file.json)")
    p.add_argument("--iterations", "-n", type=int, default=20, help="number of measured calls (default: 20)")
    p.add_argument("--warmup", "-w", type=int, default=2, help="number of warmup calls (default: 2)")
    p.set_defaults(func=cmd_bench)

    p = sub.add_parser("test", help="run a declarative test suite (.json/.yaml/.yml)")
    p.add_argument("suite_file", help="path to the suite file")
    p.add_argument("--json", action="store_true", help="output machine-readable JSON")
    p.add_argument("--junit", metavar="PATH", help="write a JUnit XML report to PATH")
    p.add_argument("--strict", action="store_true", help="treat schema warnings as failures")
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("init", help="create an example test suite file")
    p.add_argument("output_path", nargs="?", help="output path (default: mcp-tester.suite.yaml; .json for JSON)")
    p.add_argument("--force", action="store_true", help="overwrite an existing file")
    p.add_argument("--json", action="store_true", help="output machine-readable JSON")
    p.set_defaults(func=cmd_init)
    return parser


_TOOL_COMMANDS = ("call", "bench")


def _split_tool_command(argv: List[str]) -> Tuple[List[str], Optional[str], List[str]]:
    """For call/bench, separate '<target...> <tool>' from options.

    Everything after the command name that is not an option (or option value) and appears
    before the first option is part of the target; the last such token is the tool name.
    Remaining tokens (options) are returned separately.
    """
    value_opts = {"--timeout", "-t", "--env", "--header", "-H", "--args", "-a", "--iterations", "-n", "--warmup", "-w"}
    positional: List[str] = []
    options: List[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            positional.extend(argv[i + 1:])
            break
        if tok.startswith("-") and tok != "-":
            options.append(tok)
            name = tok.split("=", 1)[0]
            if name in value_opts and "=" not in tok and i + 1 < len(argv):
                options.append(argv[i + 1])
                i += 1
            i += 1
            continue
        positional.append(tok)
        i += 1
    if len(positional) < 2:
        return positional, None, options
    return positional[:-1], positional[-1], options


_GLOBAL_VALUE_OPTS = {"--timeout", "-t", "--env", "--header", "-H"}
_CMD_VALUE_OPTS = {
    "call": {"--args", "-a"},
    "bench": {"--args", "-a", "--iterations", "-n", "--warmup", "-w"},
    "test": {"--junit"},
}
_BOOL_OPTS = {"--stdio", "--json", "--strict", "--validate-args", "--force", "-h", "--help"}


def reorder_options(argv: List[str]) -> List[str]:
    """Move mcp-tester options in front of positional arguments.

    This lets users write options after the target (e.g. inspect ... --json)
    without argparse treating them as part of the server command. Tokens after a literal
    '--' are kept verbatim at the end.
    """
    if not argv or argv[0] not in ("inspect", "validate", "call", "bench", "test", "init"):
        return argv
    cmd = argv[0]
    value_opts = _GLOBAL_VALUE_OPTS | _CMD_VALUE_OPTS.get(cmd, set())
    if cmd in ("test", "init"):
        value_opts = _CMD_VALUE_OPTS.get(cmd, set())
    opts: List[str] = []
    positionals: List[str] = []
    tail: List[str] = []
    rest = argv[1:]
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            tail = ["--"] + rest[i + 1:]
            break
        name = tok.split("=", 1)[0]
        if tok.startswith("-") and tok != "-" and (name in value_opts or name in _BOOL_OPTS):
            opts.append(tok)
            if name in value_opts and "=" not in tok and i + 1 < len(rest):
                opts.append(rest[i + 1])
                i += 1
        else:
            positionals.append(tok)
        i += 1
    return [cmd] + opts + positionals + tail


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    argv = reorder_options(argv)
    parser = build_parser()
    if argv and argv[0] in _TOOL_COMMANDS:
        cmd = argv[0]
        if any(a in ("-h", "--help") for a in argv[1:]):
            parser.parse_args([cmd, "--help"])
        target_parts, tool, options = _split_tool_command(argv[1:])
        if tool is None:
            _err("%s requires <target> and <tool_name>" % cmd)
            return EXIT_USAGE
        rest = [cmd] + target_parts + options
        try:
            args = parser.parse_args(rest)
        except SystemExit as exc:
            return int(exc.code or 0)
        args.tool_name = tool
    else:
        try:
            args = parser.parse_args(argv)
        except SystemExit as exc:
            return int(exc.code or 0)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE
    try:
        return int(args.func(args))
    except SuiteError as exc:
        _err(str(exc))
        return EXIT_USAGE
    except TransportError as exc:
        return _transport_failure(exc, None, getattr(args, "json", False))
    except KeyboardInterrupt:  # pragma: no cover
        _err("interrupted")
        return 130
    except BrokenPipeError:  # pragma: no cover
        return EXIT_OK
    except MCPTesterError as exc:
        _err(str(exc))
        return EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
