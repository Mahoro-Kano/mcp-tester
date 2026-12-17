"""A small, dependency-free YAML subset parser for test suite files.

Supported syntax
----------------
* block mappings (key: value) and block sequences (- item), nested by indentation
* flow collections: [a, b] and {a: b} (may span multiple lines)
* plain, single-quoted and double-quoted scalars (with common escapes)
* block scalars "|" and ">" with optional chomping ("-"/"+")
* numbers (int/float/hex), booleans (true/false), null (null/~/empty)
* comments (#) and document markers (--- / ...)
* anchors/aliases/tags and multiple documents are rejected with a clear error

The result is composed of plain dict, list, str, int, float, bool and None
values, just like json.loads.
"""
from __future__ import annotations

import re
from typing import Any, List, Optional, Tuple


class YAMLError(ValueError):
    """Raised when the YAML input cannot be parsed."""

    def __init__(self, message: str, line: Optional[int] = None) -> None:
        if line is not None:
            message = "line %d: %s" % (line, message)
        super().__init__(message)
        self.line = line


class _Line:
    __slots__ = ("indent", "content", "no")

    def __init__(self, indent: int, content: str, no: int) -> None:
        self.indent = indent
        self.content = content
        self.no = no


_INT_RE = re.compile(r"^[-+]?[0-9]+$")
_HEX_RE = re.compile(r"^[-+]?0x[0-9a-fA-F]+$")
_OCT_RE = re.compile(r"^0o[0-7]+$")
_FLOAT_RE = re.compile(r"^[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?$")


def _strip_comment(s: str) -> str:
    """Remove a trailing comment, honouring quotes."""
    quote = None
    i = 0
    while i < len(s):
        c = s[i]
        if quote:
            if quote == '"' and c == "\\":
                i += 2
                continue
            if c == quote:
                if quote == "'" and i + 1 < len(s) and s[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        else:
            if c in ("'", '"') and (i == 0 or s[i - 1] in " \t:,[{"):
                quote = c
            elif c == "#" and (i == 0 or s[i - 1] in " \t"):
                return s[:i].rstrip()
        i += 1
    return s.rstrip()


_SIMPLE_ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v",
                   "f": "\f", "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\",
                   "N": "\x85", "_": "\xa0"}


def _unescape_double(s: str, line: int) -> str:
    out: List[str] = []
    i = 0
    while i < len(s):
        c = s[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        if i + 1 >= len(s):
            raise YAMLError("unterminated escape", line)
        n = s[i + 1]
        if n in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[n])
            i += 2
        elif n in ("x", "u", "U"):
            width = {"x": 2, "u": 4, "U": 8}[n]
            hexpart = s[i + 2:i + 2 + width]
            try:
                out.append(chr(int(hexpart, 16)))
            except ValueError:
                raise YAMLError("invalid escape \\%s%s" % (n, hexpart), line)
            i += 2 + width
        elif n == "\n":
            i += 2
        elif n in "sdwSDWbBAZzG<>0123456789 pPkK":
            # Lenient: keep unknown escapes (e.g. regex patterns such as \s or \d) verbatim.
            out.append("\\" + n)
            i += 2
        else:
            raise YAMLError("unknown escape \\%s" % n, line)
    return "".join(out)


def _scan_quoted(s: str, start: int, line: int) -> Tuple[str, int]:
    """Scan a quoted scalar starting at s[start]. Return (value, index after closing quote)."""
    q = s[start]
    i = start + 1
    buf: List[str] = []
    while i < len(s):
        c = s[i]
        if q == '"':
            if c == "\\":
                buf.append(s[i:i + 2])
                i += 2
                continue
            if c == '"':
                return _unescape_double("".join(buf), line), i + 1
            buf.append(c)
        else:
            if c == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                return "".join(buf), i + 1
            buf.append(c)
        i += 1
    raise YAMLError("unterminated quoted string", line)


def parse_scalar(s: str, line: int = 0) -> Any:
    s = s.strip()
    if s == "":
        return None
    if s[0] in ("'", '"'):
        val, end = _scan_quoted(s, 0, line)
        rest = s[end:].strip()
        if rest:
            raise YAMLError("unexpected characters after quoted string: %r" % rest, line)
        return val
    if s[0] in "&*!":
        raise YAMLError("anchors, aliases and tags are not supported by the built-in YAML parser", line)
    low = s.lower()
    if s == "~" or low == "null":
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if _INT_RE.match(s):
        return int(s)
    if _HEX_RE.match(s):
        return int(s, 16)
    if _OCT_RE.match(s):
        return int(s, 8)
    if _FLOAT_RE.match(s) and any(ch.isdigit() for ch in s):
        return float(s)
    if low in (".inf", "+.inf", "-.inf", ".nan"):
        return {"-.inf": float("-inf"), ".nan": float("nan")}.get(low, float("inf"))
    return s


class _FlowParser:
    """Parser for flow-style collections."""

    def __init__(self, text: str, line: int) -> None:
        self.s = text
        self.i = 0
        self.line = line

    def _ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in " \t\n\r":
            self.i += 1

    def parse(self) -> Any:
        self._ws()
        v = self._value()
        self._ws()
        if self.i < len(self.s):
            raise YAMLError("unexpected characters in flow value: %r" % self.s[self.i:], self.line)
        return v

    def _value(self) -> Any:
        self._ws()
        if self.i >= len(self.s):
            return None
        c = self.s[self.i]
        if c == "[":
            return self._seq()
        if c == "{":
            return self._map()
        if c in ("'", '"'):
            val, end = _scan_quoted(self.s, self.i, self.line)
            self.i = end
            return val
        start = self.i
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch in "[]{},":
                break
            if ch == ":" and (self.i + 1 >= len(self.s) or self.s[self.i + 1] in " \t,[]{}\n"):
                break
            self.i += 1
        return parse_scalar(self.s[start:self.i], self.line)

    def _seq(self) -> List[Any]:
        self.i += 1
        out: List[Any] = []
        while True:
            self._ws()
            if self.i >= len(self.s):
                raise YAMLError("unterminated flow sequence", self.line)
            if self.s[self.i] == "]":
                self.i += 1
                return out
            first = self._value()
            self._ws()
            if self.i < len(self.s) and self.s[self.i] == ":" and not isinstance(first, (list, dict)):
                self.i += 1
                self._ws()
                val = None
                if self.i < len(self.s) and self.s[self.i] not in ",]":
                    val = self._value()
                out.append({first: val})
            else:
                out.append(first)
            self._ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1
                continue
            if self.i < len(self.s) and self.s[self.i] == "]":
                self.i += 1
                return out
            raise YAMLError("expected ',' or ']' in flow sequence", self.line)

    def _map(self) -> dict:
        self.i += 1
        out: dict = {}
        while True:
            self._ws()
            if self.i >= len(self.s):
                raise YAMLError("unterminated flow mapping", self.line)
            if self.s[self.i] == "}":
                self.i += 1
                return out
            key = self._value()
            self._ws()
            val = None
            if self.i < len(self.s) and self.s[self.i] == ":":
                self.i += 1
                self._ws()
                if self.i < len(self.s) and self.s[self.i] not in ",}":
                    val = self._value()
            try:
                hash(key)
            except TypeError:
                raise YAMLError("invalid mapping key", self.line)
            out[key] = val
            self._ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1
                continue
            if self.i < len(self.s) and self.s[self.i] == "}":
                self.i += 1
                return out
            raise YAMLError("expected ',' or '}' in flow mapping", self.line)


def _find_key_colon(s: str) -> int:
    """Return index of the ':' that separates a mapping key, or -1."""
    if not s:
        return -1
    if s[0] in ("'", '"'):
        try:
            _, end = _scan_quoted(s, 0, 0)
        except YAMLError:
            return -1
        rest = s[end:]
        stripped = rest.lstrip(" ")
        if stripped.startswith(":") and (len(stripped) == 1 or stripped[1] in " \t"):
            return len(s) - len(stripped)
        return -1
    if s[0] in "[{|>":
        return -1
    depth = 0
    for i, c in enumerate(s):
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == ":" and depth == 0:
            if i + 1 >= len(s) or s[i + 1] in " \t":
                return i
    return -1


def _is_seq_entry(s: str) -> bool:
    return s == "-" or s.startswith("- ") or s.startswith("-\t")


class _Parser:
    def __init__(self, text: str) -> None:
        self.raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.lines: List[_Line] = []
        self.pos = 0

    def _scan(self) -> None:
        started = False
        ended = False
        for idx, raw in enumerate(self.raw_lines):
            no = idx + 1
            lead = raw[:len(raw) - len(raw.lstrip(" \t"))]
            if "\t" in lead:
                raise YAMLError("tabs are not allowed for indentation", no)
            indent = len(lead)
            content = _strip_comment(raw[indent:])
            if content == "":
                continue
            if content == "---":
                if started:
                    raise YAMLError("multiple YAML documents are not supported", no)
                continue
            if content == "...":
                ended = True
                continue
            if ended:
                raise YAMLError("content after document end marker", no)
            started = True
            self.lines.append(_Line(indent, content, no))

    def parse(self) -> Any:
        self._scan()
        if not self.lines:
            return None
        value = self._parse_node(self.lines[0].indent)
        if self.pos < len(self.lines):
            ln = self.lines[self.pos]
            raise YAMLError("unexpected content %r" % ln.content, ln.no)
        return value

    def _peek(self) -> Optional[_Line]:
        return self.lines[self.pos] if self.pos < len(self.lines) else None

    def _parse_node(self, indent: int) -> Any:
        line = self._peek()
        if line is None:
            return None
        if _is_seq_entry(line.content):
            return self._parse_seq(indent)
        if _find_key_colon(line.content) >= 0:
            return self._parse_map(indent)
        self.pos += 1
        return self._parse_value_inline(line.content, line, indent)

    def _collect_flow(self, text: str, line: _Line) -> str:
        def balance(s: str) -> int:
            depth = 0
            i = 0
            while i < len(s):
                c = s[i]
                if c in ("'", '"'):
                    try:
                        _, i = _scan_quoted(s, i, line.no)
                        continue
                    except YAMLError:
                        return depth  # unterminated quote on this chunk
                if c in "[{":
                    depth += 1
                elif c in "]}":
                    depth -= 1
                i += 1
            return depth

        parts = [text]
        joined = text
        while balance(joined) > 0:
            nxt = self._peek()
            if nxt is None:
                raise YAMLError("unterminated flow collection", line.no)
            self.pos += 1
            parts.append(nxt.content)
            joined = " ".join(parts)
        return joined

    def _parse_block_scalar(self, header: str, parent_indent: int, header_no: int) -> str:
        style = header[0]
        chomp = ""
        explicit = None
        for ch in header[1:].strip():
            if ch in "-+" and not chomp:
                chomp = ch
            elif ch.isdigit() and explicit is None and ch != "0":
                explicit = int(ch)
            else:
                raise YAMLError("invalid block scalar header %r" % header, header_no)
        idx = header_no  # raw index of the line following the header
        collected: List[Optional[str]] = []
        block_indent: Optional[int] = parent_indent + explicit if explicit else None
        while idx < len(self.raw_lines):
            raw = self.raw_lines[idx]
            if raw.strip() == "":
                collected.append(None)
                idx += 1
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if ind <= parent_indent:
                break
            if block_indent is None:
                block_indent = ind
            if ind < block_indent:
                break
            collected.append(raw[block_indent:])
            idx += 1
        # advance logical cursor past consumed raw lines
        while self.pos < len(self.lines) and self.lines[self.pos].no <= idx:
            self.pos += 1
        trailing = 0
        while collected and collected[-1] is None:
            collected.pop()
            trailing += 1
        # drop leading blank lines (they are part of content only as empty lines after start)
        if style == "|":
            body = "\n".join("" if c is None else c for c in collected)
        else:
            pieces: List[str] = []
            i = 0
            n = len(collected)
            while i < n:
                c = collected[i]
                if c is None:
                    blanks = 0
                    while i < n and collected[i] is None:
                        blanks += 1
                        i += 1
                    pieces.append("\n" * blanks)
                    continue
                if c.startswith((" ", "\t")):
                    lit = []
                    while i < n and collected[i] is not None and collected[i].startswith((" ", "\t")):  # type: ignore[union-attr]
                        lit.append(collected[i])  # type: ignore[arg-type]
                        i += 1
                    if pieces and not pieces[-1].endswith("\n"):
                        pieces.append("\n")
                    pieces.append("\n".join(lit))
                    if i < n:
                        pieces.append("\n")
                    continue
                if pieces and not pieces[-1].endswith("\n"):
                    pieces.append(" ")
                pieces.append(c)
                i += 1
            body = "".join(pieces)
        if not collected:
            return "\n" * trailing if chomp == "+" else ""
        if chomp == "-":
            return body
        if chomp == "+":
            return body + "\n" * (trailing + 1)
        return body + "\n"

    def _parse_value_inline(self, text: str, line: _Line, parent_indent: int) -> Any:
        text = text.strip()
        if text == "":
            nxt = self._peek()
            if nxt is not None and nxt.indent > parent_indent:
                return self._parse_node(nxt.indent)
            if nxt is not None and nxt.indent == parent_indent and _is_seq_entry(nxt.content):
                return self._parse_seq(parent_indent)
            return None
        if text[0] in "|>":
            return self._parse_block_scalar(text, parent_indent, line.no)
        if text[0] in "[{":
            return _FlowParser(self._collect_flow(text, line), line.no).parse()
        if text[0] in ("'", '"'):
            joined = text
            while True:
                try:
                    val, end = _scan_quoted(joined, 0, line.no)
                    break
                except YAMLError:
                    nxt = self._peek()
                    if nxt is None:
                        raise YAMLError("unterminated quoted string", line.no)
                    self.pos += 1
                    joined = joined + "\n" + nxt.content if joined.endswith("\\") else joined + " " + nxt.content
            if joined[end:].strip():
                raise YAMLError("unexpected characters after quoted string", line.no)
            return val
        parts = [text]
        while True:
            nxt = self._peek()
            if nxt is None or nxt.indent <= parent_indent:
                break
            if _find_key_colon(nxt.content) >= 0 or _is_seq_entry(nxt.content):
                break
            parts.append(nxt.content)
            self.pos += 1
        return parse_scalar(" ".join(parts), line.no)

    def _parse_seq(self, indent: int) -> List[Any]:
        out: List[Any] = []
        while True:
            line = self._peek()
            if line is None or line.indent < indent:
                break
            if line.indent > indent:
                raise YAMLError("unexpected indentation", line.no)
            if not _is_seq_entry(line.content):
                break
            self.pos += 1
            rest = line.content[1:]
            lead = len(rest) - len(rest.lstrip(" "))
            rest_stripped = rest.strip()
            item_indent = indent + 1 + lead
            if rest_stripped == "":
                nxt = self._peek()
                if nxt is not None and nxt.indent > indent:
                    out.append(self._parse_node(nxt.indent))
                else:
                    out.append(None)
                continue
            nested = _is_seq_entry(rest_stripped) or _find_key_colon(rest_stripped) >= 0
            if nested and rest_stripped[0] not in "[{\'\"":
                self.lines.insert(self.pos, _Line(item_indent, rest_stripped, line.no))
                out.append(self._parse_node(item_indent))
                continue
            out.append(self._parse_value_inline(rest_stripped, line, indent))
        return out

    def _parse_map(self, indent: int) -> dict:
        out: dict = {}
        while True:
            line = self._peek()
            if line is None or line.indent < indent:
                break
            if line.indent > indent:
                raise YAMLError("unexpected indentation", line.no)
            if _is_seq_entry(line.content):
                break
            colon = _find_key_colon(line.content)
            if colon < 0:
                raise YAMLError("expected 'key: value', got %r" % line.content, line.no)
            self.pos += 1
            key_text = line.content[:colon].strip()
            if key_text[:1] in ("'", '"'):
                key, end = _scan_quoted(key_text, 0, line.no)
                if key_text[end:].strip():
                    raise YAMLError("invalid mapping key %r" % key_text, line.no)
            else:
                key = parse_scalar(key_text, line.no)
                if key is None:
                    key = ""
            if isinstance(key, (list, dict)):
                raise YAMLError("invalid mapping key", line.no)
            if key in out:
                raise YAMLError("duplicate key %r" % (key,), line.no)
            value_text = line.content[colon + 1:].strip()
            out[key] = self._parse_value_inline(value_text, line, indent)
        return out


def loads(text: str) -> Any:
    """Parse a YAML document (subset) and return Python data."""
    if text.startswith("\ufeff"):
        text = text[1:]
    try:
        return _Parser(text).parse()
    except YAMLError:
        raise
    except RecursionError:
        raise YAMLError("input is nested too deeply")


def load_file(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return loads(fh.read())
