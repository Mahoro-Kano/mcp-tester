"""Schema validation engine: protocol conformance checks and a JSON Schema subset validator."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ERROR = "error"
WARNING = "warning"
INFO = "info"
_ORDER = {ERROR: 0, WARNING: 1, INFO: 2}

JSON_SCHEMA_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")
MAX_SCHEMA_DEPTH = 10
CONTENT_TYPES = ("text", "image", "audio", "resource", "resource_link")
KNOWN_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")


@dataclass
class Diagnostic:
    level: str
    path: str
    message: str
    suggestion: str = ""
    code: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "level": self.level,
            "path": self.path,
            "message": self.message,
            "suggestion": self.suggestion,
            "code": self.code,
        }

    def format(self) -> str:
        tag = {"error": "ERROR", "warning": "WARN ", "info": "INFO "}.get(self.level, self.level.upper())
        s = "[%s] %s: %s" % (tag, self.path or "$", self.message)
        if self.suggestion:
            s += "\n         hint: %s" % self.suggestion
        return s


def summarize(diags: Iterable[Diagnostic]) -> Dict[str, int]:
    counts = {ERROR: 0, WARNING: 0, INFO: 0}
    for d in diags:
        counts[d.level] = counts.get(d.level, 0) + 1
    return counts


def sort_diagnostics(diags: Iterable[Diagnostic]) -> List[Diagnostic]:
    return sorted(diags, key=lambda d: (_ORDER.get(d.level, 9), d.path))


def has_errors(diags: Iterable[Diagnostic], strict: bool = False) -> bool:
    for d in diags:
        if d.level == ERROR or (strict and d.level == WARNING):
            return True
    return False


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _typename(x: Any) -> str:
    if x is None:
        return "null"
    if isinstance(x, bool):
        return "boolean"
    if isinstance(x, int):
        return "integer"
    if isinstance(x, float):
        return "number"
    if isinstance(x, str):
        return "string"
    if isinstance(x, list):
        return "array"
    if isinstance(x, dict):
        return "object"
    return type(x).__name__


def _short(value: Any, limit: int = 80) -> str:
    try:
        s = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        s = repr(value)
    return s if len(s) <= limit else s[: limit - 3] + "..."


# ======================================================================
# JSON-RPC envelope
# ======================================================================
def validate_jsonrpc_response(message: Any, path: str = "response",
                              expect_id: Optional[Any] = None) -> List[Diagnostic]:
    """Check that a message is a well-formed JSON-RPC 2.0 response."""
    out: List[Diagnostic] = []
    if not isinstance(message, dict):
        out.append(Diagnostic(ERROR, path, "JSON-RPC message must be an object, got %s" % _typename(message),
                              "Return a JSON object with jsonrpc, id and result/error.", "jsonrpc.not_object"))
        return out
    if message.get("jsonrpc") != "2.0":
        out.append(Diagnostic(ERROR, path + ".jsonrpc",
                              "jsonrpc must be the string \"2.0\", got %s" % _short(message.get("jsonrpc")),
                              'Set "jsonrpc": "2.0" on every message.', "jsonrpc.version"))
    if "id" not in message:
        out.append(Diagnostic(ERROR, path + ".id", "response is missing 'id'",
                              "Echo the id of the request.", "jsonrpc.id_missing"))
    elif expect_id is not None and message.get("id") != expect_id:
        out.append(Diagnostic(ERROR, path + ".id", "response id %s does not match request id %s"
                              % (_short(message.get("id")), _short(expect_id)),
                              "Echo the request id unchanged.", "jsonrpc.id_mismatch"))
    elif not isinstance(message.get("id"), (str, int)) or isinstance(message.get("id"), bool):
        out.append(Diagnostic(WARNING, path + ".id", "id should be a string or integer",
                              "Use string or integer ids.", "jsonrpc.id_type"))
    has_result = "result" in message
    has_error = "error" in message
    if has_result and has_error:
        out.append(Diagnostic(ERROR, path, "response contains both 'result' and 'error'",
                              "Return exactly one of result or error.", "jsonrpc.result_and_error"))
    if not has_result and not has_error:
        out.append(Diagnostic(ERROR, path, "response contains neither 'result' nor 'error'",
                              "Return a result object or an error object.", "jsonrpc.no_result"))
    if has_error:
        err = message["error"]
        if not isinstance(err, dict):
            out.append(Diagnostic(ERROR, path + ".error", "error must be an object",
                                  'Use {"code": <int>, "message": <string>}.', "jsonrpc.error_shape"))
        else:
            if not _is_int(err.get("code")):
                out.append(Diagnostic(ERROR, path + ".error.code", "error.code must be an integer",
                                      "Use a standard JSON-RPC error code such as -32601.", "jsonrpc.error_code"))
            if not isinstance(err.get("message"), str):
                out.append(Diagnostic(ERROR, path + ".error.message", "error.message must be a string",
                                      "Provide a human readable error message.", "jsonrpc.error_message"))
    return out


# ======================================================================
# initialize
# ======================================================================
def validate_initialize_result(result: Any, path: str = "initialize.result") -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if not isinstance(result, dict):
        out.append(Diagnostic(ERROR, path, "initialize result must be an object, got %s" % _typename(result),
                              "Return {protocolVersion, capabilities, serverInfo}.", "init.not_object"))
        return out
    pv = result.get("protocolVersion")
    if "protocolVersion" not in result:
        out.append(Diagnostic(ERROR, path + ".protocolVersion", "missing required field 'protocolVersion'",
                              'Return e.g. "protocolVersion": "2025-06-18".', "init.protocol_missing"))
    elif not isinstance(pv, str):
        out.append(Diagnostic(ERROR, path + ".protocolVersion", "protocolVersion must be a string",
                              "Use a date-formatted version string.", "init.protocol_type"))
    else:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", pv):
            out.append(Diagnostic(WARNING, path + ".protocolVersion",
                                  "protocolVersion %r is not in YYYY-MM-DD format" % pv,
                                  "Use a published MCP protocol version such as 2025-06-18.",
                                  "init.protocol_format"))
        elif pv not in KNOWN_PROTOCOL_VERSIONS:
            out.append(Diagnostic(INFO, path + ".protocolVersion",
                                  "protocolVersion %r is not a version known to mcp-tester" % pv,
                                  "Known versions: %s." % ", ".join(KNOWN_PROTOCOL_VERSIONS),
                                  "init.protocol_unknown"))
    caps = result.get("capabilities")
    if "capabilities" not in result:
        out.append(Diagnostic(ERROR, path + ".capabilities", "missing required field 'capabilities'",
                              'Return "capabilities": {} at minimum.', "init.capabilities_missing"))
    elif not isinstance(caps, dict):
        out.append(Diagnostic(ERROR, path + ".capabilities", "capabilities must be an object",
                              "Use an object mapping capability names to objects.", "init.capabilities_type"))
    else:
        for key, val in caps.items():
            if not isinstance(val, dict):
                out.append(Diagnostic(ERROR, "%s.capabilities.%s" % (path, key),
                                      "capability %r must be an object, got %s" % (key, _typename(val)),
                                      'Use e.g. "%s": {} or "%s": {"listChanged": true}.' % (key, key),
                                      "init.capability_shape"))
            elif key in ("tools", "resources", "prompts") and "listChanged" in val \
                    and not isinstance(val["listChanged"], bool):
                out.append(Diagnostic(ERROR, "%s.capabilities.%s.listChanged" % (path, key),
                                      "listChanged must be a boolean", "Use true or false.",
                                      "init.list_changed_type"))
        if not any(k in caps for k in ("tools", "resources", "prompts")):
            out.append(Diagnostic(INFO, path + ".capabilities",
                                  "server declares none of tools/resources/prompts",
                                  "Declare capabilities for the features the server implements.",
                                  "init.no_features"))
    info = result.get("serverInfo")
    if "serverInfo" not in result:
        out.append(Diagnostic(ERROR, path + ".serverInfo", "missing required field 'serverInfo'",
                              'Return "serverInfo": {"name": ..., "version": ...}.', "init.server_info_missing"))
    elif not isinstance(info, dict):
        out.append(Diagnostic(ERROR, path + ".serverInfo", "serverInfo must be an object",
                              'Use {"name": ..., "version": ...}.', "init.server_info_type"))
    else:
        for f in ("name", "version"):
            if f not in info:
                out.append(Diagnostic(ERROR, "%s.serverInfo.%s" % (path, f),
                                      "serverInfo.%s is required" % f,
                                      "Provide serverInfo.%s as a string." % f, "init.server_info_field"))
            elif not isinstance(info[f], str):
                out.append(Diagnostic(ERROR, "%s.serverInfo.%s" % (path, f),
                                      "serverInfo.%s must be a string" % f,
                                      "Use a string value.", "init.server_info_field_type"))
    if "instructions" in result and not isinstance(result["instructions"], str):
        out.append(Diagnostic(ERROR, path + ".instructions", "instructions must be a string",
                              "Provide instructions as plain text.", "init.instructions_type"))
    return out


# ======================================================================
# JSON Schema checking (schema-of-schema)
# ======================================================================
def _resolve_pointer(root: Any, ref: str) -> Tuple[bool, Any]:
    if ref == "#":
        return True, root
    if not ref.startswith("#/"):
        return False, None
    cur = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


_NON_NEGATIVE_INT_KEYS = ("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties",
                          "minContains", "maxContains")
_NUMBER_KEYS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
_SUBSCHEMA_MAPS = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")
_SUBSCHEMA_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SUBSCHEMA_SINGLE = ("items", "additionalProperties", "not", "if", "then", "else", "contains",
                     "propertyNames", "additionalItems", "unevaluatedProperties", "unevaluatedItems")


class _SchemaChecker:
    def __init__(self, root: Any) -> None:
        self.root = root
        self.out: List[Diagnostic] = []
        self._seen_depth_warning = False

    def add(self, level: str, path: str, message: str, suggestion: str = "", code: str = "") -> None:
        self.out.append(Diagnostic(level, path, message, suggestion, code))

    def check(self, schema: Any, path: str, depth: int = 0) -> None:
        if isinstance(schema, bool):
            return
        if not isinstance(schema, dict):
            self.add(ERROR, path, "schema must be an object (or boolean), got %s" % _typename(schema),
                     "Use a JSON Schema object.", "schema.not_object")
            return
        if depth > MAX_SCHEMA_DEPTH and not self._seen_depth_warning:
            self._seen_depth_warning = True
            self.add(WARNING, path, "schema nesting deeper than %d levels" % MAX_SCHEMA_DEPTH,
                     "Flatten the schema; deeply nested schemas are hard for LLMs to fill correctly.",
                     "schema.too_deep")

        if "$ref" in schema:
            ref = schema["$ref"]
            if not isinstance(ref, str):
                self.add(ERROR, path + ".$ref", "$ref must be a string", "Use a URI reference string.",
                         "schema.ref_type")
            elif not ref.startswith("#"):
                self.add(WARNING, path + ".$ref", "external $ref %r cannot be resolved by most LLM clients" % ref,
                         "Inline the referenced schema or use a local '#/$defs/...' reference.",
                         "schema.ref_external")
            else:
                ok, _ = _resolve_pointer(self.root, ref)
                if not ok:
                    self.add(WARNING, path + ".$ref", "local $ref %r cannot be resolved" % ref,
                             "Fix the JSON pointer or add the missing definition.", "schema.ref_unresolved")

        if "type" in schema:
            t = schema["type"]
            types = t if isinstance(t, list) else [t]
            if isinstance(t, list):
                if not t:
                    self.add(ERROR, path + ".type", "type array must not be empty", "List at least one type.",
                             "schema.type_empty")
                if len(set(map(str, t))) != len(t):
                    self.add(WARNING, path + ".type", "type array contains duplicates", "Remove duplicates.",
                             "schema.type_duplicate")
            for item in types:
                if not isinstance(item, str) or item not in JSON_SCHEMA_TYPES:
                    self.add(ERROR, path + ".type", "invalid type %s" % _short(item),
                             "Use one of: %s." % ", ".join(JSON_SCHEMA_TYPES), "schema.type_invalid")
            if isinstance(t, list) and not all(isinstance(i, str) for i in t):
                pass

        declared = schema.get("type")
        declared_set = set(declared) if isinstance(declared, list) else ({declared} if isinstance(declared, str) else set())

        for key in _SUBSCHEMA_MAPS:
            if key in schema:
                val = schema[key]
                if not isinstance(val, dict):
                    self.add(ERROR, "%s.%s" % (path, key), "%s must be an object" % key,
                             "Map names to schemas.", "schema.map_type")
                    continue
                for name, sub in val.items():
                    if key == "patternProperties":
                        self._check_regex(name, "%s.patternProperties[%r]" % (path, name))
                    self.check(sub, "%s.%s.%s" % (path, key, name), depth + 1)

        for key in _SUBSCHEMA_LISTS:
            if key in schema:
                val = schema[key]
                if not isinstance(val, list):
                    self.add(ERROR, "%s.%s" % (path, key), "%s must be an array of schemas" % key,
                             "Use an array.", "schema.list_type")
                    continue
                if not val and key in ("allOf", "anyOf", "oneOf"):
                    self.add(ERROR, "%s.%s" % (path, key), "%s must not be empty" % key,
                             "Provide at least one subschema.", "schema.list_empty")
                for i, sub in enumerate(val):
                    self.check(sub, "%s.%s[%d]" % (path, key, i), depth + 1)

        for key in _SUBSCHEMA_SINGLE:
            if key in schema:
                val = schema[key]
                if key == "items" and isinstance(val, list):
                    for i, sub in enumerate(val):
                        self.check(sub, "%s.items[%d]" % (path, i), depth + 1)
                elif key in ("additionalProperties", "additionalItems", "unevaluatedProperties") \
                        and isinstance(val, bool):
                    continue
                else:
                    self.check(val, "%s.%s" % (path, key), depth + 1)

        if "required" in schema:
            req = schema["required"]
            if not isinstance(req, list):
                self.add(ERROR, path + ".required", "required must be an array of strings",
                         'Use e.g. "required": ["name"].', "schema.required_type")
            else:
                seen = set()
                props = schema.get("properties")
                for i, name in enumerate(req):
                    rp = "%s.required[%d]" % (path, i)
                    if not isinstance(name, str):
                        self.add(ERROR, rp, "required entries must be strings, got %s" % _typename(name),
                                 "Use property names.", "schema.required_item_type")
                        continue
                    if name in seen:
                        self.add(WARNING, rp, "duplicate required entry %r" % name, "Remove duplicates.",
                                 "schema.required_duplicate")
                    seen.add(name)
                    if not isinstance(props, dict) or name not in props:
                        self.add(ERROR, rp, "required field %r is not defined in properties" % name,
                                 "Add %r to properties or remove it from required." % name,
                                 "schema.required_undefined")

        if "enum" in schema:
            enum = schema["enum"]
            if not isinstance(enum, list):
                self.add(ERROR, path + ".enum", "enum must be an array", "Use an array of allowed values.",
                         "schema.enum_type")
            else:
                if not enum:
                    self.add(ERROR, path + ".enum", "enum must not be empty", "List at least one value.",
                             "schema.enum_empty")
                dumped = [_short(v, 10000) for v in enum]
                if len(set(dumped)) != len(dumped):
                    self.add(WARNING, path + ".enum", "enum contains duplicate values", "Remove duplicates.",
                             "schema.enum_duplicate")
                if declared_set:
                    for i, v in enumerate(enum):
                        if not _matches_any_type(v, declared_set):
                            self.add(WARNING, "%s.enum[%d]" % (path, i),
                                     "enum value %s does not match declared type %s" % (_short(v), sorted(declared_set)),
                                     "Make enum values consistent with 'type'.", "schema.enum_type_mismatch")

        for key in _NON_NEGATIVE_INT_KEYS:
            if key in schema:
                v = schema[key]
                if not _is_int(v) or v < 0:
                    self.add(ERROR, "%s.%s" % (path, key), "%s must be a non-negative integer, got %s" % (key, _short(v)),
                             "Use an integer >= 0.", "schema.limit_type")
        for key in _NUMBER_KEYS:
            if key in schema:
                v = schema[key]
                if key.startswith("exclusive") and isinstance(v, bool):
                    self.add(INFO, "%s.%s" % (path, key), "%s is a boolean (draft-04 style)" % key,
                             "Prefer numeric %s (draft-06+)." % key, "schema.exclusive_draft04")
                elif not _is_number(v):
                    self.add(ERROR, "%s.%s" % (path, key), "%s must be a number, got %s" % (key, _short(v)),
                             "Use a numeric value.", "schema.limit_type")
        if "multipleOf" in schema:
            v = schema["multipleOf"]
            if not _is_number(v) or v <= 0:
                self.add(ERROR, path + ".multipleOf", "multipleOf must be a number > 0, got %s" % _short(v),
                         "Use a positive number.", "schema.multiple_of")
        for lo, hi in (("minLength", "maxLength"), ("minItems", "maxItems"), ("minProperties", "maxProperties"),
                       ("minimum", "maximum")):
            a, b = schema.get(lo), schema.get(hi)
            if _is_number(a) and _is_number(b) and not isinstance(a, bool) and not isinstance(b, bool) and a > b:
                self.add(ERROR, path, "%s (%s) is greater than %s (%s)" % (lo, a, hi, b),
                         "Ensure %s <= %s." % (lo, hi), "schema.limit_order")
        if "pattern" in schema:
            if not isinstance(schema["pattern"], str):
                self.add(ERROR, path + ".pattern", "pattern must be a string", "Use a regular expression string.",
                         "schema.pattern_type")
            else:
                self._check_regex(schema["pattern"], path + ".pattern")
        if "uniqueItems" in schema and not isinstance(schema["uniqueItems"], bool):
            self.add(ERROR, path + ".uniqueItems", "uniqueItems must be a boolean", "Use true or false.",
                     "schema.unique_items_type")
        for key in ("description", "title"):
            if key in schema and not isinstance(schema[key], str):
                self.add(WARNING, "%s.%s" % (path, key), "%s should be a string" % key, "Use a string.",
                         "schema.text_type")
        if "dependentRequired" in schema and not isinstance(schema["dependentRequired"], dict):
            self.add(ERROR, path + ".dependentRequired", "dependentRequired must be an object",
                     "Map property names to arrays of required names.", "schema.dependent_required_type")

        # LLM-oriented hints for object properties.
        props = schema.get("properties")
        if isinstance(props, dict):
            if "object" not in declared_set and declared_set:
                self.add(INFO, path, "properties declared but type is %s" % sorted(declared_set),
                         'Set "type": "object".', "schema.properties_without_object")
            for name, sub in props.items():
                if isinstance(sub, dict) and not sub.get("description") and "$ref" not in sub:
                    self.add(WARNING, "%s.properties.%s" % (path, name),
                             "property %r has no description" % name,
                             "Add a description so the LLM knows what to pass.", "schema.property_no_description")
        if "array" in declared_set and "items" not in schema and "prefixItems" not in schema:
            self.add(WARNING, path, "array schema has no 'items'",
                     "Describe the element type with 'items'.", "schema.array_no_items")

    def _check_regex(self, pattern: str, path: str) -> None:
        try:
            re.compile(pattern)
        except re.error as exc:
            self.add(ERROR, path, "invalid regular expression %r: %s" % (pattern, exc),
                     "Fix the regex syntax.", "schema.pattern_invalid")


def _matches_any_type(value: Any, types: Sequence[str]) -> bool:
    actual = _typename(value)
    for t in types:
        if t == actual:
            return True
        if t == "integer" and isinstance(value, float) and value.is_integer():
            return True
        if t == "number" and actual == "integer":
            return True
    return False


def validate_json_schema(schema: Any, path: str = "schema") -> List[Diagnostic]:
    """Check that *schema* is a well-formed JSON Schema (structural checks + LLM hints)."""
    checker = _SchemaChecker(schema)
    checker.check(schema, path)
    return checker.out


def validate_input_schema(schema: Any, path: str = "inputSchema") -> List[Diagnostic]:
    """Validate a tool inputSchema: must be a JSON Schema of type object."""
    out: List[Diagnostic] = []
    if not isinstance(schema, dict):
        out.append(Diagnostic(ERROR, path, "inputSchema must be an object, got %s" % _typename(schema),
                              'Use {"type": "object", "properties": {...}}.', "input_schema.not_object"))
        return out
    t = schema.get("type")
    if "type" not in schema:
        out.append(Diagnostic(ERROR, path + ".type", 'inputSchema is missing "type"',
                              'Set "type": "object".', "input_schema.type_missing"))
    elif t != "object":
        out.append(Diagnostic(ERROR, path + ".type", 'inputSchema type must be "object", got %s' % _short(t),
                              'Set "type": "object".', "input_schema.type_not_object"))
    if "properties" not in schema:
        level = WARNING if not schema.get("required") else ERROR
        out.append(Diagnostic(level, path + ".properties", "inputSchema has no 'properties'",
                              'Declare "properties": {} (empty object if the tool takes no arguments).',
                              "input_schema.properties_missing"))
    out.extend(validate_json_schema(schema, path))
    return out


# ======================================================================
# tools / resources / prompts listings
# ======================================================================
def validate_tools_list(tools: Any, path: str = "tools") -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if not isinstance(tools, list):
        out.append(Diagnostic(ERROR, path, "tools/list result must contain a 'tools' array, got %s" % _typename(tools),
                              'Return {"tools": [...]}.', "tools.not_array"))
        return out
    names: Dict[str, int] = {}
    for i, tool in enumerate(tools):
        tp = "%s[%d]" % (path, i)
        if not isinstance(tool, dict):
            out.append(Diagnostic(ERROR, tp, "tool must be an object", "Use an object.", "tools.item_not_object"))
            continue
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            out.append(Diagnostic(ERROR, tp + ".name", "tool name must be a non-empty string",
                                  "Give every tool a unique name.", "tools.name"))
            label = tp
        else:
            label = "tool '%s'" % name
            if name in names:
                out.append(Diagnostic(ERROR, tp + ".name", "duplicate tool name %r (also at %s[%d])"
                                      % (name, path, names[name]), "Tool names must be unique.", "tools.duplicate"))
            names.setdefault(name, i)
            if not re.match(r"^[A-Za-z0-9_.\-]{1,128}$", name):
                out.append(Diagnostic(WARNING, tp + ".name",
                                      "tool name %r contains characters outside [A-Za-z0-9_.-]" % name,
                                      "Use simple ASCII names; some LLM providers restrict tool names.",
                                      "tools.name_chars"))
        tp_label = tp
        desc = tool.get("description")
        if desc is None or desc == "":
            out.append(Diagnostic(WARNING, tp_label + ".description", "%s has no description" % label,
                                  "Add a description explaining what the tool does and when to use it.",
                                  "tools.no_description"))
        elif not isinstance(desc, str):
            out.append(Diagnostic(ERROR, tp_label + ".description", "description must be a string",
                                  "Use a string.", "tools.description_type"))
        if "inputSchema" not in tool:
            out.append(Diagnostic(ERROR, tp_label + ".inputSchema", "%s is missing inputSchema" % label,
                                  'Add "inputSchema": {"type": "object", "properties": {}}.',
                                  "tools.input_schema_missing"))
        else:
            for d in validate_input_schema(tool["inputSchema"], tp_label + ".inputSchema"):
                out.append(d)
        if "outputSchema" in tool:
            osch = tool["outputSchema"]
            for d in validate_json_schema(osch, tp_label + ".outputSchema"):
                out.append(d)
            if isinstance(osch, dict) and osch.get("type") not in (None, "object"):
                out.append(Diagnostic(WARNING, tp_label + ".outputSchema.type",
                                      'outputSchema type should be "object"', 'Set "type": "object".',
                                      "tools.output_schema_type"))
        if "annotations" in tool and not isinstance(tool["annotations"], dict):
            out.append(Diagnostic(ERROR, tp_label + ".annotations", "annotations must be an object",
                                  "Use an object.", "tools.annotations_type"))
        for key in ("title",):
            if key in tool and not isinstance(tool[key], str):
                out.append(Diagnostic(WARNING, "%s.%s" % (tp_label, key), "%s should be a string" % key,
                                      "Use a string.", "tools.title_type"))
    if not tools:
        out.append(Diagnostic(INFO, path, "server exposes no tools", "", "tools.empty"))
    return out


def validate_resources_list(resources: Any, path: str = "resources") -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if not isinstance(resources, list):
        out.append(Diagnostic(ERROR, path, "resources/list result must contain a 'resources' array, got %s"
                              % _typename(resources), 'Return {"resources": [...]}.', "resources.not_array"))
        return out
    seen = set()
    for i, res in enumerate(resources):
        rp = "%s[%d]" % (path, i)
        if not isinstance(res, dict):
            out.append(Diagnostic(ERROR, rp, "resource must be an object", "Use an object.",
                                  "resources.item_not_object"))
            continue
        uri = res.get("uri")
        if not isinstance(uri, str) or not uri:
            out.append(Diagnostic(ERROR, rp + ".uri", "resource uri must be a non-empty string",
                                  "Provide a URI.", "resources.uri"))
        else:
            if uri in seen:
                out.append(Diagnostic(WARNING, rp + ".uri", "duplicate resource uri %r" % uri,
                                      "Resource URIs should be unique.", "resources.duplicate"))
            seen.add(uri)
            if ":" not in uri:
                out.append(Diagnostic(WARNING, rp + ".uri", "resource uri %r has no scheme" % uri,
                                      "Use a URI such as file:///path or custom://name.", "resources.uri_scheme"))
        if not isinstance(res.get("name"), str) or not res.get("name"):
            out.append(Diagnostic(ERROR, rp + ".name", "resource name must be a non-empty string",
                                  "Provide a name.", "resources.name"))
        for key in ("description", "mimeType", "title"):
            if key in res and not isinstance(res[key], str):
                out.append(Diagnostic(ERROR, "%s.%s" % (rp, key), "%s must be a string" % key, "Use a string.",
                                      "resources.field_type"))
        if "size" in res and not _is_int(res["size"]):
            out.append(Diagnostic(ERROR, rp + ".size", "size must be an integer", "Use an integer byte size.",
                                  "resources.size_type"))
        if not res.get("description"):
            out.append(Diagnostic(INFO, rp + ".description", "resource %r has no description" % (res.get("name") or uri),
                                  "Add a description to help clients choose resources.",
                                  "resources.no_description"))
    return out


def validate_prompts_list(prompts: Any, path: str = "prompts") -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if not isinstance(prompts, list):
        out.append(Diagnostic(ERROR, path, "prompts/list result must contain a 'prompts' array, got %s"
                              % _typename(prompts), 'Return {"prompts": [...]}.', "prompts.not_array"))
        return out
    seen = set()
    for i, p in enumerate(prompts):
        pp = "%s[%d]" % (path, i)
        if not isinstance(p, dict):
            out.append(Diagnostic(ERROR, pp, "prompt must be an object", "Use an object.", "prompts.item_not_object"))
            continue
        name = p.get("name")
        if not isinstance(name, str) or not name:
            out.append(Diagnostic(ERROR, pp + ".name", "prompt name must be a non-empty string", "Provide a name.",
                                  "prompts.name"))
        else:
            if name in seen:
                out.append(Diagnostic(ERROR, pp + ".name", "duplicate prompt name %r" % name,
                                      "Prompt names must be unique.", "prompts.duplicate"))
            seen.add(name)
        if "description" in p and not isinstance(p["description"], str):
            out.append(Diagnostic(ERROR, pp + ".description", "description must be a string", "Use a string.",
                                  "prompts.description_type"))
        elif not p.get("description"):
            out.append(Diagnostic(INFO, pp + ".description", "prompt %r has no description" % name,
                                  "Add a description.", "prompts.no_description"))
        if "arguments" in p:
            args = p["arguments"]
            if not isinstance(args, list):
                out.append(Diagnostic(ERROR, pp + ".arguments", "arguments must be an array",
                                      "Use an array of argument descriptors.", "prompts.arguments_type"))
            else:
                arg_names = set()
                for j, a in enumerate(args):
                    ap = "%s.arguments[%d]" % (pp, j)
                    if not isinstance(a, dict):
                        out.append(Diagnostic(ERROR, ap, "argument must be an object", "Use an object.",
                                              "prompts.argument_not_object"))
                        continue
                    if not isinstance(a.get("name"), str) or not a.get("name"):
                        out.append(Diagnostic(ERROR, ap + ".name", "argument name must be a non-empty string",
                                              "Provide a name.", "prompts.argument_name"))
                    elif a["name"] in arg_names:
                        out.append(Diagnostic(WARNING, ap + ".name", "duplicate argument name %r" % a["name"],
                                              "Argument names should be unique.", "prompts.argument_duplicate"))
                    else:
                        arg_names.add(a["name"])
                    if "required" in a and not isinstance(a["required"], bool):
                        out.append(Diagnostic(ERROR, ap + ".required", "required must be a boolean",
                                              "Use true or false.", "prompts.argument_required_type"))
                    if "description" in a and not isinstance(a["description"], str):
                        out.append(Diagnostic(ERROR, ap + ".description", "description must be a string",
                                              "Use a string.", "prompts.argument_description_type"))
    return out


# ======================================================================
# instance validation against a JSON Schema (subset)
# ======================================================================
class _InstanceValidator:
    def __init__(self, root: Any) -> None:
        self.root = root
        self.out: List[Diagnostic] = []

    def add(self, path: str, message: str, suggestion: str = "", code: str = "") -> None:
        self.out.append(Diagnostic(ERROR, path, message, suggestion, code))

    def _resolve(self, schema: Dict[str, Any]) -> Optional[Any]:
        ref = schema.get("$ref")
        if isinstance(ref, str):
            ok, target = _resolve_pointer(self.root, ref)
            if ok:
                return target
        return None

    def validate(self, instance: Any, schema: Any, path: str, depth: int = 0) -> None:
        if depth > 64:
            return
        if schema is True:
            return
        if schema is False:
            self.add(path, "value is not allowed here (schema is false)", "", "args.false_schema")
            return
        if not isinstance(schema, dict):
            return
        if "$ref" in schema:
            target = self._resolve(schema)
            if target is None:
                self.out.append(Diagnostic(WARNING, path, "cannot resolve $ref %r; skipping" % schema.get("$ref"),
                                           "", "args.ref_unresolved"))
            else:
                self.validate(instance, target, path, depth + 1)

        if "type" in schema:
            t = schema["type"]
            types = t if isinstance(t, list) else [t]
            types = [x for x in types if isinstance(x, str)]
            if types and not _matches_any_type(instance, types):
                self.add(path, "expected type %s, got %s" % (" or ".join(types), _typename(instance)),
                         "Pass a value of type %s." % " or ".join(types), "args.type")
                return

        if "enum" in schema and isinstance(schema["enum"], list):
            if not any(_json_equal(instance, v) for v in schema["enum"]):
                self.add(path, "value %s is not one of %s" % (_short(instance), _short(schema["enum"])),
                         "Use one of the allowed enum values.", "args.enum")
        if "const" in schema and not _json_equal(instance, schema["const"]):
            self.add(path, "value must equal %s" % _short(schema["const"]), "", "args.const")

        for key in ("allOf",):
            if isinstance(schema.get(key), list):
                for sub in schema[key]:
                    self.validate(instance, sub, path, depth + 1)
        if isinstance(schema.get("anyOf"), list):
            if not any(self._ok(instance, sub, depth + 1) for sub in schema["anyOf"]):
                self.add(path, "value does not match any of the anyOf schemas",
                         "Match at least one alternative.", "args.any_of")
        if isinstance(schema.get("oneOf"), list):
            n = sum(1 for sub in schema["oneOf"] if self._ok(instance, sub, depth + 1))
            if n != 1:
                self.add(path, "value must match exactly one oneOf schema, matched %d" % n, "", "args.one_of")
        if "not" in schema and self._ok(instance, schema["not"], depth + 1):
            self.add(path, "value must not match the 'not' schema", "", "args.not")
        if "if" in schema:
            branch = schema.get("then") if self._ok(instance, schema["if"], depth + 1) else schema.get("else")
            if branch is not None:
                self.validate(instance, branch, path, depth + 1)

        if isinstance(instance, dict):
            self._object(instance, schema, path, depth)
        elif isinstance(instance, list):
            self._array(instance, schema, path, depth)
        elif isinstance(instance, str):
            self._string(instance, schema, path)
        elif _is_number(instance):
            self._number(instance, schema, path)

    def _ok(self, instance: Any, schema: Any, depth: int) -> bool:
        saved = self.out
        self.out = []
        self.validate(instance, schema, "", depth)
        ok = not any(d.level == ERROR for d in self.out)
        self.out = saved
        return ok

    def _object(self, instance: Dict[str, Any], schema: Dict[str, Any], path: str, depth: int) -> None:
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req = schema.get("required")
        if isinstance(req, list):
            for name in req:
                if isinstance(name, str) and name not in instance:
                    self.add(path, "missing required property %r" % name, "Provide %r." % name, "args.required")
        for name, value in instance.items():
            cpath = "%s.%s" % (path, name) if path else name
            if name in props:
                self.validate(value, props[name], cpath, depth + 1)
                continue
            matched = False
            pp = schema.get("patternProperties")
            if isinstance(pp, dict):
                for pat, sub in pp.items():
                    try:
                        if re.search(pat, name):
                            matched = True
                            self.validate(value, sub, cpath, depth + 1)
                    except re.error:
                        pass
            if matched:
                continue
            ap = schema.get("additionalProperties", True)
            if ap is False:
                self.add(cpath, "additional property %r is not allowed" % name,
                         "Remove it or check the property name.", "args.additional")
            elif isinstance(ap, dict):
                self.validate(value, ap, cpath, depth + 1)
        for key in ("minProperties", "maxProperties"):
            lim = schema.get(key)
            if _is_int(lim):
                if key == "minProperties" and len(instance) < lim:
                    self.add(path, "object has fewer than %d properties" % lim, "", "args.min_properties")
                if key == "maxProperties" and len(instance) > lim:
                    self.add(path, "object has more than %d properties" % lim, "", "args.max_properties")
        dep = schema.get("dependentRequired")
        if isinstance(dep, dict):
            for name, needed in dep.items():
                if name in instance and isinstance(needed, list):
                    for n in needed:
                        if n not in instance:
                            self.add(path, "property %r requires %r" % (name, n), "", "args.dependent_required")

    def _array(self, instance: List[Any], schema: Dict[str, Any], path: str, depth: int) -> None:
        items = schema.get("items")
        prefix = schema.get("prefixItems")
        start = 0
        if isinstance(prefix, list):
            for i, sub in enumerate(prefix):
                if i < len(instance):
                    self.validate(instance[i], sub, "%s[%d]" % (path, i), depth + 1)
            start = len(prefix)
        if isinstance(items, list):  # draft-04 tuple
            for i, sub in enumerate(items):
                if i < len(instance):
                    self.validate(instance[i], sub, "%s[%d]" % (path, i), depth + 1)
        elif items is not None:
            for i in range(start, len(instance)):
                self.validate(instance[i], items, "%s[%d]" % (path, i), depth + 1)
        if _is_int(schema.get("minItems")) and len(instance) < schema["minItems"]:
            self.add(path, "array has fewer than %d items" % schema["minItems"], "", "args.min_items")
        if _is_int(schema.get("maxItems")) and len(instance) > schema["maxItems"]:
            self.add(path, "array has more than %d items" % schema["maxItems"], "", "args.max_items")
        if schema.get("uniqueItems") is True:
            dumped = [_short(v, 100000) for v in instance]
            if len(set(dumped)) != len(dumped):
                self.add(path, "array items must be unique", "", "args.unique_items")

    def _string(self, instance: str, schema: Dict[str, Any], path: str) -> None:
        if _is_int(schema.get("minLength")) and len(instance) < schema["minLength"]:
            self.add(path, "string is shorter than minLength %d" % schema["minLength"], "", "args.min_length")
        if _is_int(schema.get("maxLength")) and len(instance) > schema["maxLength"]:
            self.add(path, "string is longer than maxLength %d" % schema["maxLength"], "", "args.max_length")
        pat = schema.get("pattern")
        if isinstance(pat, str):
            try:
                if re.search(pat, instance) is None:
                    self.add(path, "string does not match pattern %r" % pat, "", "args.pattern")
            except re.error:
                pass

    def _number(self, instance: float, schema: Dict[str, Any], path: str) -> None:
        mn, mx = schema.get("minimum"), schema.get("maximum")
        if _is_number(mn):
            if schema.get("exclusiveMinimum") is True:
                if instance <= mn:
                    self.add(path, "value must be > %s" % mn, "", "args.exclusive_minimum")
            elif instance < mn:
                self.add(path, "value must be >= %s" % mn, "", "args.minimum")
        if _is_number(mx):
            if schema.get("exclusiveMaximum") is True:
                if instance >= mx:
                    self.add(path, "value must be < %s" % mx, "", "args.exclusive_maximum")
            elif instance > mx:
                self.add(path, "value must be <= %s" % mx, "", "args.maximum")
        emn, emx = schema.get("exclusiveMinimum"), schema.get("exclusiveMaximum")
        if _is_number(emn) and instance <= emn:
            self.add(path, "value must be > %s" % emn, "", "args.exclusive_minimum")
        if _is_number(emx) and instance >= emx:
            self.add(path, "value must be < %s" % emx, "", "args.exclusive_maximum")
        mo = schema.get("multipleOf")
        if _is_number(mo) and mo > 0:
            q = instance / mo
            if abs(q - round(q)) > 1e-9:
                self.add(path, "value must be a multiple of %s" % mo, "", "args.multiple_of")


def _json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return set(a) == set(b) and all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def validate_instance(instance: Any, schema: Any, path: str = "arguments") -> List[Diagnostic]:
    """Validate a JSON value against a JSON Schema subset."""
    v = _InstanceValidator(schema)
    v.validate(instance, schema, path)
    return v.out


def validate_tool_arguments(arguments: Any, input_schema: Any, path: str = "arguments") -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        out.append(Diagnostic(ERROR, path, "tool arguments must be an object, got %s" % _typename(arguments),
                              "Pass a JSON object of named arguments.", "args.not_object"))
        return out
    if not isinstance(input_schema, dict):
        return out
    return validate_instance(arguments, input_schema, path)


# ======================================================================
# tool call results
# ======================================================================
def validate_tool_result(result: Any, path: str = "result", output_schema: Any = None) -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if not isinstance(result, dict):
        out.append(Diagnostic(ERROR, path, "tools/call result must be an object, got %s" % _typename(result),
                              'Return {"content": [...]}.', "call_result.not_object"))
        return out
    if "isError" in result and not isinstance(result["isError"], bool):
        out.append(Diagnostic(ERROR, path + ".isError", "isError must be a boolean, got %s" % _typename(result["isError"]),
                              "Use true or false.", "call_result.is_error_type"))
    if "content" not in result and "structuredContent" not in result:
        out.append(Diagnostic(ERROR, path + ".content", "result is missing 'content'",
                              'Return "content": [{"type": "text", "text": "..."}].', "call_result.content_missing"))
    elif "content" not in result:
        out.append(Diagnostic(WARNING, path + ".content", "result has structuredContent but no 'content'",
                              "Also include a text content block for backwards compatibility.",
                              "call_result.content_missing_structured"))
    content = result.get("content")
    if content is not None:
        if not isinstance(content, list):
            out.append(Diagnostic(ERROR, path + ".content", "content must be an array, got %s" % _typename(content),
                                  "Wrap content blocks in an array.", "call_result.content_type"))
        else:
            if not content and not result.get("isError"):
                out.append(Diagnostic(INFO, path + ".content", "content array is empty", "", "call_result.content_empty"))
            for i, block in enumerate(content):
                bp = "%s.content[%d]" % (path, i)
                if not isinstance(block, dict):
                    out.append(Diagnostic(ERROR, bp, "content block must be an object", "Use an object.",
                                          "call_result.block_not_object"))
                    continue
                btype = block.get("type")
                if not isinstance(btype, str):
                    out.append(Diagnostic(ERROR, bp + ".type", "content block is missing string 'type'",
                                          "Set type to one of: %s." % ", ".join(CONTENT_TYPES),
                                          "call_result.block_type_missing"))
                    continue
                if btype not in CONTENT_TYPES:
                    out.append(Diagnostic(ERROR, bp + ".type", "unknown content type %r" % btype,
                                          "Use one of: %s." % ", ".join(CONTENT_TYPES),
                                          "call_result.block_type_unknown"))
                    continue
                required: Tuple[str, ...] = ()
                if btype == "text":
                    required = ("text",)
                elif btype in ("image", "audio"):
                    required = ("data", "mimeType")
                elif btype == "resource_link":
                    required = ("uri", "name")
                for f in required:
                    if f not in block:
                        out.append(Diagnostic(ERROR, "%s.%s" % (bp, f), "%s content is missing %r" % (btype, f),
                                              "Add the %r field." % f, "call_result.block_field_missing"))
                    elif not isinstance(block[f], str):
                        out.append(Diagnostic(ERROR, "%s.%s" % (bp, f), "%r must be a string" % f, "Use a string.",
                                              "call_result.block_field_type"))
                if btype == "resource":
                    res = block.get("resource")
                    if not isinstance(res, dict):
                        out.append(Diagnostic(ERROR, bp + ".resource", "resource content requires a 'resource' object",
                                              'Add "resource": {"uri": ..., "text": ...}.',
                                              "call_result.resource_missing"))
                    else:
                        if not isinstance(res.get("uri"), str):
                            out.append(Diagnostic(ERROR, bp + ".resource.uri", "resource.uri must be a string",
                                                  "Provide the resource URI.", "call_result.resource_uri"))
                        if "text" not in res and "blob" not in res:
                            out.append(Diagnostic(ERROR, bp + ".resource", "resource must contain 'text' or 'blob'",
                                                  "Include the resource contents.", "call_result.resource_body"))
    sc = result.get("structuredContent")
    if sc is not None and not isinstance(sc, dict):
        out.append(Diagnostic(ERROR, path + ".structuredContent", "structuredContent must be an object",
                              "Return an object.", "call_result.structured_type"))
    if isinstance(output_schema, dict) and not result.get("isError"):
        if sc is None:
            out.append(Diagnostic(WARNING, path + ".structuredContent",
                                  "tool declares outputSchema but result has no structuredContent",
                                  "Return structuredContent conforming to outputSchema.",
                                  "call_result.structured_missing"))
        else:
            for d in validate_instance(sc, output_schema, path + ".structuredContent"):
                out.append(d)
    return out


def extract_text(result: Any) -> str:
    """Concatenate textual content of a tools/call (or resources/read, prompts/get) result."""
    if not isinstance(result, dict):
        return "" if result is None else str(result)
    parts: List[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                if isinstance(block.get("text"), str):
                    parts.append(block["text"])
                elif isinstance(block.get("resource"), dict) and isinstance(block["resource"].get("text"), str):
                    parts.append(block["resource"]["text"])
            elif isinstance(block, str):
                parts.append(block)
    elif isinstance(content, str):
        parts.append(content)
    contents = result.get("contents")  # resources/read
    if isinstance(contents, list):
        for c in contents:
            if isinstance(c, dict) and isinstance(c.get("text"), str):
                parts.append(c["text"])
    messages = result.get("messages")  # prompts/get
    if isinstance(messages, list):
        for m in messages:
            c = m.get("content") if isinstance(m, dict) else None
            if isinstance(c, dict) and isinstance(c.get("text"), str):
                parts.append(c["text"])
            elif isinstance(c, dict) and isinstance(c.get("resource"), dict) \
                    and isinstance(c["resource"].get("text"), str):
                parts.append(c["resource"]["text"])
    return "\n".join(parts)


def validate_resource_result(result: Any, path: str = "result") -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if not isinstance(result, dict):
        out.append(Diagnostic(ERROR, path, "resources/read result must be an object", "", "resource_result.not_object"))
        return out
    contents = result.get("contents")
    if not isinstance(contents, list):
        out.append(Diagnostic(ERROR, path + ".contents", "resources/read result must contain a 'contents' array",
                              'Return {"contents": [{"uri": ..., "text": ...}]}.', "resource_result.contents"))
        return out
    for i, c in enumerate(contents):
        cp = "%s.contents[%d]" % (path, i)
        if not isinstance(c, dict):
            out.append(Diagnostic(ERROR, cp, "content must be an object", "", "resource_result.item"))
            continue
        if not isinstance(c.get("uri"), str):
            out.append(Diagnostic(ERROR, cp + ".uri", "uri must be a string", "", "resource_result.uri"))
        if "text" not in c and "blob" not in c:
            out.append(Diagnostic(ERROR, cp, "content must contain 'text' or 'blob'", "", "resource_result.body"))
    return out


def validate_prompt_result(result: Any, path: str = "result") -> List[Diagnostic]:
    out: List[Diagnostic] = []
    if not isinstance(result, dict):
        out.append(Diagnostic(ERROR, path, "prompts/get result must be an object", "", "prompt_result.not_object"))
        return out
    msgs = result.get("messages")
    if not isinstance(msgs, list):
        out.append(Diagnostic(ERROR, path + ".messages", "prompts/get result must contain a 'messages' array",
                              'Return {"messages": [{"role": "user", "content": {...}}]}.', "prompt_result.messages"))
        return out
    for i, m in enumerate(msgs):
        mp = "%s.messages[%d]" % (path, i)
        if not isinstance(m, dict):
            out.append(Diagnostic(ERROR, mp, "message must be an object", "", "prompt_result.message"))
            continue
        if m.get("role") not in ("user", "assistant"):
            out.append(Diagnostic(ERROR, mp + ".role", "role must be 'user' or 'assistant'", "", "prompt_result.role"))
        c = m.get("content")
        if not isinstance(c, dict) or not isinstance(c.get("type"), str):
            out.append(Diagnostic(ERROR, mp + ".content", "content must be a content block object with 'type'", "",
                                  "prompt_result.content"))
    return out
