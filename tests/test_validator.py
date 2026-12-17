from __future__ import annotations

import unittest

import _helpers  # noqa: F401
from mcp_tester import validator as v


def codes(diags, level=None):
    return [d.code for d in diags if level is None or d.level == level]


class JsonRpcTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(v.validate_jsonrpc_response({"jsonrpc": "2.0", "id": 1, "result": {}}), [])

    def test_bad_version_and_missing_result(self):
        d = v.validate_jsonrpc_response({"jsonrpc": "1.0", "id": 1})
        self.assertIn("jsonrpc.version", codes(d, "error"))
        self.assertIn("jsonrpc.no_result", codes(d, "error"))

    def test_error_shape(self):
        d = v.validate_jsonrpc_response({"jsonrpc": "2.0", "id": 1, "error": {"code": "x"}})
        self.assertIn("jsonrpc.error_code", codes(d))
        self.assertIn("jsonrpc.error_message", codes(d))

    def test_not_object(self):
        self.assertTrue(v.has_errors(v.validate_jsonrpc_response([1])))


class InitializeTests(unittest.TestCase):
    def test_valid(self):
        res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
               "serverInfo": {"name": "s", "version": "1"}}
        self.assertFalse(v.has_errors(v.validate_initialize_result(res)))

    def test_missing_fields(self):
        d = v.validate_initialize_result({})
        c = codes(d, "error")
        self.assertIn("init.protocol_missing", c)
        self.assertIn("init.capabilities_missing", c)
        self.assertIn("init.server_info_missing", c)

    def test_bad_types(self):
        d = v.validate_initialize_result({"protocolVersion": 5, "capabilities": [], "serverInfo": {"name": 1}})
        c = codes(d, "error")
        self.assertIn("init.protocol_type", c)
        self.assertIn("init.capabilities_type", c)
        self.assertIn("init.server_info_field", c)
        self.assertIn("init.server_info_field_type", c)


GOOD_TOOL = {
    "name": "echo",
    "description": "Echo",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "t"}},
                    "required": ["text"]},
}


class ToolsListTests(unittest.TestCase):
    def test_good_tool(self):
        self.assertEqual(v.validate_tools_list([GOOD_TOOL]), [])

    def test_required_undefined(self):
        tool = {"name": "bad", "description": "d", "inputSchema": {
            "type": "object", "properties": {"a": {"type": "string", "description": "a"}},
            "required": ["missing"]}}
        d = v.validate_tools_list([tool])
        self.assertIn("schema.required_undefined", codes(d, "error"))
        self.assertTrue(any("tools[0].inputSchema.required[0]" == x.path for x in d))

    def test_missing_description_warnings(self):
        tool = {"name": "nodesc", "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}}}}
        d = v.validate_tools_list([tool])
        self.assertFalse(v.has_errors(d))
        self.assertIn("tools.no_description", codes(d, "warning"))
        self.assertIn("schema.property_no_description", codes(d, "warning"))
        self.assertTrue(v.has_errors(d, strict=True))

    def test_input_schema_rules(self):
        self.assertIn("input_schema.type_not_object", codes(v.validate_input_schema({"type": "string"})))
        self.assertIn("input_schema.type_missing", codes(v.validate_input_schema({"properties": {}})))
        self.assertIn("input_schema.not_object", codes(v.validate_input_schema("x")))
        self.assertIn("tools.input_schema_missing", codes(v.validate_tools_list([{"name": "a", "description": "d"}])))
        d = v.validate_input_schema({"type": "object", "properties": []})
        self.assertIn("schema.map_type", codes(d, "error"))

    def test_type_enum_items_constraints(self):
        schema = {"type": "object", "properties": {
            "a": {"type": "strng", "description": "x"},
            "b": {"type": "string", "enum": "abc", "description": "x"},
            "c": {"type": "array", "items": {"type": "integer", "minimum": "0"}, "description": "x"},
            "d": {"type": "string", "minLength": -1, "pattern": "([", "description": "x"},
            "e": {"type": "number", "minimum": 10, "maximum": 1, "description": "x"},
            "f": {"type": "string", "maxLength": "3", "description": "x"},
        }}
        c = codes(v.validate_input_schema(schema), "error")
        for expected in ("schema.type_invalid", "schema.enum_type", "schema.limit_type", "schema.pattern_invalid",
                         "schema.limit_order"):
            self.assertIn(expected, c)

    def test_nested_array_items_and_refs(self):
        schema = {"type": "object", "$defs": {"pos": {"type": "integer", "minimum": 0, "description": "p"}},
                  "properties": {
                      "list": {"type": "array", "description": "l",
                               "items": {"type": "object", "description": "o",
                                         "properties": {"n": {"$ref": "#/$defs/pos"}}}},
                      "bad": {"$ref": "#/$defs/nope"},
                      "ext": {"$ref": "https://example.com/schema.json"},
                  }}
        d = v.validate_input_schema(schema)
        self.assertFalse(v.has_errors(d))
        c = codes(d, "warning")
        self.assertIn("schema.ref_unresolved", c)
        self.assertIn("schema.ref_external", c)

    def test_deep_nesting_warning(self):
        s = {"type": "string", "description": "leaf"}
        for _ in range(14):
            s = {"type": "object", "description": "o", "properties": {"c": s}}
        s["type"] = "object"
        self.assertIn("schema.too_deep", codes(v.validate_input_schema(s), "warning"))

    def test_duplicate_and_invalid_names(self):
        d = v.validate_tools_list([GOOD_TOOL, GOOD_TOOL, "nope"])
        c = codes(d, "error")
        self.assertIn("tools.duplicate", c)
        self.assertIn("tools.item_not_object", c)
        self.assertIn("tools.not_array", codes(v.validate_tools_list({})))


class ResourcesPromptsTests(unittest.TestCase):
    def test_resources(self):
        self.assertFalse(v.has_errors(v.validate_resources_list(
            [{"uri": "file:///a", "name": "a", "description": "d"}])))
        c = codes(v.validate_resources_list([{"name": "a"}, {"uri": "noscheme", "name": 3}]), "error")
        self.assertIn("resources.uri", c)
        self.assertIn("resources.name", c)
        self.assertIn("resources.not_array", codes(v.validate_resources_list(None)))

    def test_prompts(self):
        self.assertFalse(v.has_errors(v.validate_prompts_list(
            [{"name": "p", "description": "d", "arguments": [{"name": "x", "required": True}]}])))
        c = codes(v.validate_prompts_list([{"name": ""}, {"name": "q", "arguments": [{"required": "yes"}]}]), "error")
        self.assertIn("prompts.name", c)
        self.assertIn("prompts.argument_name", c)
        self.assertIn("prompts.argument_required_type", c)


class ArgumentValidationTests(unittest.TestCase):
    schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 2, "maxLength": 5},
            "n": {"type": "integer", "minimum": 0, "maximum": 10},
            "mode": {"type": "string", "enum": ["a", "b"]},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "obj": {"type": "object", "properties": {"k": {"type": "boolean"}}, "required": ["k"]},
            "num": {"type": "number", "exclusiveMinimum": 0},
            "u": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        },
        "required": ["text"],
        "additionalProperties": False,
    }

    def test_valid(self):
        self.assertEqual(v.validate_tool_arguments(
            {"text": "abc", "n": 3, "mode": "a", "tags": ["x"], "obj": {"k": True}, "num": 1.5, "u": 2},
            self.schema), [])

    def test_failures(self):
        d = v.validate_tool_arguments(
            {"text": "a", "n": 11, "mode": "z", "tags": [1], "obj": {}, "num": 0, "u": [], "extra": 1}, self.schema)
        c = codes(d)
        for expected in ("args.min_length", "args.maximum", "args.enum", "args.type", "args.required",
                         "args.exclusive_minimum", "args.any_of", "args.additional"):
            self.assertIn(expected, c)
        paths = [x.path for x in d]
        self.assertIn("arguments.tags[0]", paths)
        self.assertIn("arguments.extra", paths)

    def test_missing_required_and_non_object(self):
        self.assertIn("args.required", codes(v.validate_tool_arguments({}, self.schema)))
        self.assertIn("args.not_object", codes(v.validate_tool_arguments([1], self.schema)))
        self.assertEqual(v.validate_tool_arguments(None, self.schema)[0].code, "args.required")

    def test_refs(self):
        schema = {"type": "object", "$defs": {"pos": {"type": "integer", "minimum": 1}},
                  "properties": {"n": {"$ref": "#/$defs/pos"}}}
        self.assertEqual(v.validate_tool_arguments({"n": 2}, schema), [])
        self.assertIn("args.minimum", codes(v.validate_tool_arguments({"n": 0}, schema)))

    def test_bool_not_integer(self):
        self.assertIn("args.type", codes(v.validate_instance(True, {"type": "integer"})))
        self.assertEqual(v.validate_instance(2.0, {"type": "integer"}), [])
        self.assertIn("args.type", codes(v.validate_instance(2.5, {"type": "integer"})))


class ResultValidationTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(v.validate_tool_result({"content": [{"type": "text", "text": "hi"}], "isError": False}), [])
        self.assertEqual(v.validate_tool_result({"content": [
            {"type": "image", "data": "AAAA", "mimeType": "image/png"},
            {"type": "resource", "resource": {"uri": "file:///a", "text": "x"}},
        ]}), [])

    def test_invalid(self):
        c = codes(v.validate_tool_result({"content": [{"type": "text"}], "isError": "nope"}), "error")
        self.assertIn("call_result.is_error_type", c)
        self.assertIn("call_result.block_field_missing", c)
        self.assertIn("call_result.content_missing", codes(v.validate_tool_result({})))
        self.assertIn("call_result.content_type", codes(v.validate_tool_result({"content": "x"})))
        self.assertIn("call_result.block_type_unknown", codes(v.validate_tool_result({"content": [{"type": "weird"}]})))
        self.assertIn("call_result.not_object", codes(v.validate_tool_result([])))

    def test_output_schema(self):
        out = {"type": "object", "properties": {"sum": {"type": "number"}}, "required": ["sum"]}
        self.assertFalse(v.has_errors(v.validate_tool_result({"content": [], "structuredContent": {"sum": 1}},
                                                                      output_schema=out)))
        d = v.validate_tool_result({"content": [], "structuredContent": {"sum": "x"}}, output_schema=out)
        self.assertIn("args.type", codes(d))
        d = v.validate_tool_result({"content": []}, output_schema=out)
        self.assertIn("call_result.structured_missing", codes(d, "warning"))

    def test_extract_text(self):
        self.assertEqual(v.extract_text({"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}),
                         "a\nb")
        self.assertEqual(v.extract_text({"contents": [{"uri": "u", "text": "r"}]}), "r")
        self.assertEqual(v.extract_text({"messages": [{"role": "user", "content": {"type": "text", "text": "p"}}]}), "p")

    def test_resource_and_prompt_results(self):
        self.assertEqual(v.validate_resource_result({"contents": [{"uri": "u", "text": "t"}]}), [])
        self.assertTrue(v.has_errors(v.validate_resource_result({"contents": [{"text": "t"}]})))
        self.assertEqual(v.validate_prompt_result(
            {"messages": [{"role": "user", "content": {"type": "text", "text": "t"}}]}), [])
        self.assertTrue(v.has_errors(v.validate_prompt_result({"messages": [{"role": "system", "content": {}}]})))


if __name__ == "__main__":
    unittest.main()
