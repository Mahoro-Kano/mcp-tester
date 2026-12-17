#!/usr/bin/env python3
"""Built-in mock MCP server speaking newline-delimited JSON-RPC over stdio.

It exposes normal tools, deliberately broken schemas, a tool returning
isError=true, resources and prompts. Options (environment variables):

* MOCK_NO_RESOURCES=1 / MOCK_NO_PROMPTS=1  - do not advertise those capabilities
* MOCK_BAD_INIT=1                          - return a malformed initialize result
* MOCK_HANG=1                              - never answer tools/call (timeout tests)
* MOCK_EXIT_EARLY=1                        - exit immediately after printing to stderr
* MOCK_NOISE=1                             - write a non-JSON line to stdout at startup
"""
from __future__ import annotations

import json
import os
import sys
import time

PROTOCOL_VERSION = "2025-06-18"

TOOLS = [
    {
        "name": "echo",
        "description": "Echo back the given text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to echo back"},
                "upper": {"type": "boolean", "description": "Upper-case the text", "default": False},
            },
            "required": ["text"],
        },
    },
    {
        "name": "add",
        "description": "Add two numbers and return the sum as JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "a": {"type": "number", "description": "First operand"},
                "b": {"type": "number", "description": "Second operand"},
            },
            "required": ["a", "b"],
        },
    },
    {
        "name": "bad_required",
        "description": "Tool whose required list references an undefined property.",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"type": "string", "description": "A value"}},
            "required": ["missing_field"],
        },
    },
    {
        "name": "no_description",
        "inputSchema": {
            "type": "object",
            "properties": {"x": {"type": "integer"}},
        },
    },
    {
        "name": "fail_tool",
        "description": "Always fails with isError=true.",
        "inputSchema": {
            "type": "object",
            "properties": {"reason": {"type": "string", "description": "Failure reason"}},
        },
    },
    {
        "name": "slow",
        "description": "Sleep for the given number of milliseconds.",
        "inputSchema": {
            "type": "object",
            "properties": {"ms": {"type": "integer", "description": "Milliseconds to sleep", "minimum": 0}},
        },
    },
    {
        "name": "bad_result",
        "description": "Returns a malformed tools/call result.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

RESOURCES = [
    {"uri": "mock://readme", "name": "readme", "description": "Mock readme file", "mimeType": "text/plain"},
    {"uri": "mock://config", "name": "config", "description": "Mock JSON config", "mimeType": "application/json"},
]
RESOURCE_BODIES = {
    "mock://readme": ("text/plain", "Hello from the mock MCP server readme."),
    "mock://config": ("application/json", '{"debug": true, "retries": 3}'),
}

PROMPTS = [
    {
        "name": "greet",
        "description": "Generate a greeting.",
        "arguments": [{"name": "name", "description": "Who to greet", "required": True}],
    },
    {"name": "summarize", "description": "Summarize text."},
]


def text_result(text, is_error=False):
    result = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    return result


def call_tool(params):
    name = params.get("name")
    args = params.get("arguments") or {}
    if name == "echo":
        if "text" not in args:
            return None, {"code": -32602, "message": "missing required argument 'text'"}
        text = str(args["text"])
        if args.get("upper"):
            text = text.upper()
        return text_result(text), None
    if name == "add":
        try:
            total = args["a"] + args["b"]
        except (KeyError, TypeError):
            return text_result("invalid operands", True), None
        return dict(text_result(json.dumps({"sum": total})), structuredContent={"sum": total}), None
    if name in ("bad_required", "no_description"):
        return text_result("ok"), None
    if name == "fail_tool":
        return text_result("failure: " + str(args.get("reason", "unknown")), True), None
    if name == "slow":
        time.sleep(float(args.get("ms", 10)) / 1000.0)
        return text_result("slept"), None
    if name == "bad_result":
        return {"content": [{"type": "text"}], "isError": "nope"}, None
    return None, {"code": -32602, "message": "Unknown tool: %s" % name}


def handle(msg):
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        if os.environ.get("MOCK_BAD_INIT"):
            return {"protocolVersion": 5, "serverInfo": {"name": "mock"}}, None
        caps = {"tools": {"listChanged": False}}
        if not os.environ.get("MOCK_NO_RESOURCES"):
            caps["resources"] = {}
        if not os.environ.get("MOCK_NO_PROMPTS"):
            caps["prompts"] = {}
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": caps,
            "serverInfo": {"name": "mock-mcp-server", "version": "0.1.0"},
            "instructions": "Mock server for mcp-tester tests.",
        }, None
    if method == "ping":
        return {}, None
    if method == "tools/list":
        return {"tools": TOOLS}, None
    if method == "tools/call":
        if os.environ.get("MOCK_HANG"):
            time.sleep(60)
        return call_tool(params)
    if method == "resources/list":
        return {"resources": RESOURCES}, None
    if method == "resources/read":
        uri = params.get("uri")
        if uri not in RESOURCE_BODIES:
            return None, {"code": -32002, "message": "Resource not found: %s" % uri}
        mime, body = RESOURCE_BODIES[uri]
        return {"contents": [{"uri": uri, "mimeType": mime, "text": body}]}, None
    if method == "prompts/list":
        return {"prompts": PROMPTS}, None
    if method == "prompts/get":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "greet":
            return {"description": "Generate a greeting.", "messages": [
                {"role": "user", "content": {"type": "text", "text": "Hello, %s!" % args.get("name", "world")}}]}, None
        if name == "summarize":
            return {"messages": [{"role": "user", "content": {"type": "text", "text": "Summarize this."}}]}, None
        return None, {"code": -32602, "message": "Unknown prompt: %s" % name}
    return None, {"code": -32601, "message": "Method not found: %s" % method}


def main():
    sys.stderr.write("mock server starting\n")
    sys.stderr.flush()
    if os.environ.get("MOCK_EXIT_EARLY"):
        sys.stderr.write("fatal: mock server crashed on startup\n")
        sys.stderr.flush()
        sys.exit(3)
    if os.environ.get("MOCK_NOISE"):
        sys.stdout.write("this is not json\n")
        sys.stdout.flush()
    initialized = False
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" not in msg:
            if msg.get("method") == "notifications/initialized":
                initialized = True
                sys.stderr.write("client initialized\n")
                sys.stderr.flush()
            continue
        result, error = handle(msg)
        if error is not None:
            resp = {"jsonrpc": "2.0", "id": msg["id"], "error": error}
        else:
            resp = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        # Occasionally emit a notification before the response to test interleaving.
        if msg.get("method") == "ping":
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/message",
                                         "params": {"level": "info", "data": "pong"}}) + "\n")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    sys.stderr.write("mock server exiting (initialized=%s)\n" % initialized)
    return 0


if __name__ == "__main__":
    sys.exit(main())
