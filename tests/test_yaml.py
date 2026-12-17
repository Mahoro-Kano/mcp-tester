from __future__ import annotations

import unittest

import _helpers  # noqa: F401
from mcp_tester import minyaml
from mcp_tester.minyaml import YAMLError


class YAMLTests(unittest.TestCase):
    def test_basic_mapping_and_types(self):
        data = minyaml.loads(r"""
# comment
name: demo
count: 3
ratio: 1.5
neg: -2
exp: 1e3
enabled: true
disabled: False
nothing: null
tilde: ~
empty:
hex: 0x1f
""")
        self.assertEqual(data["name"], "demo")
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["ratio"], 1.5)
        self.assertEqual(data["neg"], -2)
        self.assertEqual(data["exp"], 1000.0)
        self.assertIs(data["enabled"], True)
        self.assertIs(data["disabled"], False)
        self.assertIsNone(data["nothing"])
        self.assertIsNone(data["tilde"])
        self.assertIsNone(data["empty"])
        self.assertEqual(data["hex"], 31)

    def test_strings_and_quotes(self):
        data = minyaml.loads(r"""
plain: hello world # trailing comment
single: 'it''s # not a comment'
double: "line1\nline2\t\"q\""
url: http://example.com/a#b
colon: key: value
yes: yes
date: 2026-01-01
regex: "^a\s+$"
""")
        self.assertEqual(data["plain"], "hello world")
        self.assertEqual(data["single"], "it's # not a comment")
        self.assertEqual(data["double"], 'line1\nline2\t"q"')
        self.assertEqual(data["url"], "http://example.com/a#b")
        self.assertEqual(data["colon"], "key: value")
        self.assertEqual(data["yes"], "yes")
        self.assertEqual(data["date"], "2026-01-01")
        self.assertEqual(data["regex"], r"^a\s+$")

    def test_nested_structures(self):
        data = minyaml.loads(r"""
server:
  command: [python3, server.py]
  env:
    A: "1"
  headers: {X-A: 1, "X-B": two}
tests:
  - name: one
    type: call_tool
    arguments:
      nested:
        list:
          - 1
          - 2
      flow: [a, [b, c], {d: e}]
  -
    name: two
    type: ping
  - just a string
  - - 1
    - 2
""")
        self.assertEqual(data["server"]["command"], ["python3", "server.py"])
        self.assertEqual(data["server"]["env"], {"A": "1"})
        self.assertEqual(data["server"]["headers"], {"X-A": 1, "X-B": "two"})
        t = data["tests"]
        self.assertEqual(t[0]["arguments"]["nested"]["list"], [1, 2])
        self.assertEqual(t[0]["arguments"]["flow"], ["a", ["b", "c"], {"d": "e"}])
        self.assertEqual(t[1], {"name": "two", "type": "ping"})
        self.assertEqual(t[2], "just a string")
        self.assertEqual(t[3], [1, 2])

    def test_sequence_at_same_indent_as_key(self):
        data = minyaml.loads("tests:\n- a\n- b\nother: 1\n")
        self.assertEqual(data, {"tests": ["a", "b"], "other": 1})

    def test_block_scalars(self):
        data = minyaml.loads("lit: |\n  a\n  b\nfold: >\n  a\n  b\nstrip: |-\n  a\n  b\nkeep: |+\n  a\n\nnext: 1\n")
        self.assertEqual(data["lit"], "a\nb\n")
        self.assertEqual(data["fold"], "a b\n")
        self.assertEqual(data["strip"], "a\nb")
        self.assertEqual(data["keep"], "a\n\n")
        self.assertEqual(data["next"], 1)

    def test_multiline_flow_and_quoted(self):
        data = minyaml.loads("a: [1, 2,\n  3]\nb: \"multi\n  line\"\n")
        self.assertEqual(data["a"], [1, 2, 3])
        self.assertEqual(data["b"], "multi line")

    def test_document_markers_and_empty(self):
        self.assertEqual(minyaml.loads("---\na: 1\n...\n"), {"a": 1})
        self.assertIsNone(minyaml.loads("# only comment\n"))

    def test_errors(self):
        for bad in ['a: "unterminated\n', "a: [1, 2\n", "a: 1\na: 2\n", "a: &anchor x\n", "---\na: 1\n---\nb: 2\n"]:
            with self.assertRaises(YAMLError, msg=bad):
                minyaml.loads(bad)


if __name__ == "__main__":
    unittest.main()
