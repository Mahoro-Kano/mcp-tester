# Contributing

Thanks for your interest in mcp-tester!

## Setup

mcp-tester targets Python 3.9+ and uses only the standard library.

    git clone https://github.com/Mahoro-Kano/mcp-tester.git
    cd mcp-tester
    PYTHONPATH=src python3 -m mcp_tester --version

## Running tests

    python3 -m unittest discover -s tests -v
    PYTHONPATH=src python3 -m unittest discover -s tests -v

The suite starts the built-in mock stdio server (tests/mock_server.py) and a local HTTP/SSE mock
server (tests/mock_http_server.py), so no network access is required.

## Guidelines

- Keep the runtime dependency-free (standard library only) and compatible with Python 3.9
  (use from __future__ import annotations; avoid match statements and runtime X | Y unions).
- Add or update tests for every behavior change.
- Update README.md, README_ZH.md and CHANGELOG.md when user-facing behavior changes.
- Keep diagnostic messages actionable: include a path and a suggestion.

## Pull requests

1. Create a branch from main.
2. Make your change with tests.
3. Ensure the full test suite passes.
4. Open a pull request describing the change.
