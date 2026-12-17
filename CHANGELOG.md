# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-17

### Added
- MCP client with stdio (subprocess, newline-delimited JSON-RPC 2.0, stderr capture, timeouts, graceful shutdown) and Streamable HTTP transports (application/json and SSE responses, Mcp-Session-Id).
- Protocol operations: initialize, notifications/initialized, ping, tools/list, tools/call, resources/list, resources/read, prompts/list, prompts/get, with per-request timing.
- Schema validation engine with error/warning/info diagnostics: JSON-RPC envelopes, initialize result, tools/resources/prompts listings, deep tool inputSchema checks, tool argument validation and tools/call result validation.
- Declarative test suites in JSON and YAML (built-in YAML subset parser) with assertions for tool existence, schema errors, isError, contains/not_contains, regex, json_equals/json_contains and max_ms.
- Reports: human-readable terminal output, JSON (--json) and JUnit XML (--junit). Exit codes: 0 pass, 1 failure, 2 connection/usage error.
- CLI commands: inspect, validate, call, bench, test, init.
- Built-in mock stdio and HTTP/SSE MCP servers and a unittest suite.
