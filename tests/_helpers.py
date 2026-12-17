"""Shared helpers for the test suite."""
from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
TESTS = os.path.join(ROOT, "tests")
MOCK_SERVER = os.path.join(TESTS, "mock_server.py")

for p in (SRC, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)


def mock_command(*extra):
    return [sys.executable, MOCK_SERVER] + list(extra)


def mock_target():
    import shlex

    return shlex.join(mock_command())


def run_cli(*argv):
    """Run the CLI in-process; return (exit_code, stdout, stderr)."""
    from mcp_tester.cli import main

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_cli_json(*argv):
    code, out, err = run_cli(*argv)
    return code, json.loads(out), err
