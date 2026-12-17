# mcp-tester

[中文文档](README_ZH.md)

Command-line debugging, schema validation and automated testing for **MCP (Model Context Protocol)** servers.

- **Zero runtime dependencies** - pure Python standard library, Python 3.9+.
- **stdio and Streamable HTTP** transports (JSON and SSE responses, Mcp-Session-Id).
- **Schema validation** of protocol responses and tool inputSchemas, with actionable diagnostics.
- **Declarative test suites** in JSON or YAML, with JSON and JUnit XML reports for CI.
- **Latency benchmarking** of individual tools.

## Installation

mcp-tester has no third-party dependencies. From a checkout:

    pip install .
    # or, without installing, run from the source tree:
    PYTHONPATH=src python -m mcp_tester --help

With [uv](https://docs.astral.sh/uv/):

    uv venv && uv pip install .

## Quick start

A *target* is either a stdio server command or an http(s):// URL. The transport is detected automatically.

    # Inspect a local stdio server
    mcp-tester inspect python3 tests/mock_server.py

    # Inspect a remote HTTP server
    mcp-tester inspect http://127.0.0.1:8000/mcp

    # Validate protocol responses and all tool schemas (exit 1 on errors)
    mcp-tester validate python3 tests/mock_server.py
    mcp-tester validate python3 tests/mock_server.py --strict   # warnings fail too

    # Call a tool
    mcp-tester call "python3 tests/mock_server.py" echo --args '{"text": "hello"}' --validate-args

    # Benchmark a tool
    mcp-tester bench python3 tests/mock_server.py echo --args '{"text": "hello"}' --iterations 50 --warmup 5

    # Create and run a test suite
    mcp-tester init mcp-tester.suite.yaml
    mcp-tester test examples/mock_suite.yaml --junit report.xml

## Commands

| Command | Description |
| --- | --- |
| inspect TARGET | initialize, then list tools, resources and prompts; shows protocol version, server info, capabilities, timings and validation findings |
| validate TARGET [--strict] | full protocol and schema validation; exit 1 on errors (or warnings with --strict) |
| call TARGET TOOL [--args JSON] [--validate-args] | call a tool, show content, timing and result-format validation |
| bench TARGET TOOL [--args JSON] [--iterations N] [--warmup W] | latency stats: min, avg, p50, p95, max, success/failure counts and distribution |
| test SUITE [--json] [--junit PATH] [--strict] | run a declarative JSON/YAML suite |
| init [PATH] [--force] | write an example suite (use a .json extension for JSON) |

Common options for commands that connect to a server: --timeout SECONDS, --stdio (force stdio),
--env KEY=VALUE, --header "Key: Value", --json. All subcommands support --json.
Use -- before server arguments that start with a dash: mcp-tester inspect -- python server.py --port 1.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | success |
| 1 | test or validation failure |
| 2 | connection error, invalid arguments or invalid suite file |

## Test suite format

    name: my suite
    server:
      command: [python3, server.py]   # or: url: http://127.0.0.1:8000/mcp
      env: {LOG_LEVEL: debug}         # stdio only
      headers: {Authorization: "Bearer ..."}   # HTTP only
      timeout: 10
    tests:
      - name: handshake
        type: handshake
        expect: {protocol_version: "2025-06-18"}
      - name: schemas
        type: validate_schemas
        expect: {no_schema_errors: true}
      - name: tools exist
        type: list_tools
        expect: {tools_exist: [echo], tools_absent: [debug_only]}
      - name: echo
        type: call_tool
        tool: echo
        arguments: {text: hello}
        expect:
          is_error: false
          contains: hello
          not_contains: error
          regex: "^hello$"
          max_ms: 2000
      - name: json output
        type: call_tool
        tool: add
        arguments: {a: 2, b: 3}
        expect:
          json_equals: {path: "$.sum", value: 5}
          json_contains: {sum: 5}
      - name: resource
        type: read_resource
        uri: mock://readme
        expect: {contains: readme}
      - name: prompt
        type: get_prompt
        prompt: greet
        arguments: {name: world}
        expect: {contains: world}

Test types: handshake, ping, validate_schemas, list_tools, list_resources, list_prompts, call_tool,
read_resource, get_prompt.

Expectations: protocol_version, server_name, tools_exist, tools_absent, resources_exist, prompts_exist,
no_schema_errors, max_schema_warnings, is_error, contains, not_contains, regex, not_regex, json_equals,
json_contains, equals, max_ms, result_valid.

Relative script paths in command are resolved against the suite file's directory when they do not exist
relative to the current directory. See [examples/](examples/).

The built-in YAML parser supports mappings, lists, plain/quoted strings, numbers, booleans, null, comments,
flow collections and block scalars (| and >). Anchors, aliases, tags and multiple documents are not supported.

## Validation checks

- JSON-RPC 2.0 envelope (jsonrpc version, id, exactly one of result/error, error shape).
- initialize result: protocolVersion, capabilities, serverInfo.
- tools/list, resources/list, prompts/list field conformance.
- Tool inputSchema: must be type object, properties must be an object, required entries must exist in
  properties; recursive checks of types, enum, array items, numeric/string/array constraints and regex patterns.
- LLM-oriented warnings: missing tool or property descriptions, unresolvable or external $ref, deep nesting.
- tools/call arguments against inputSchema (types, required, enum, ranges, patterns, additionalProperties,
  anyOf/oneOf/allOf, local $ref) and result structure (content array, block types and required fields, isError).

Diagnostics are graded error / warning / info and include a path and a fix suggestion.

## Development

    python3 -m unittest discover -s tests -v
    PYTHONPATH=src python3 -m unittest discover -s tests -v

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
