# mcp-tester

[English](README.md)

面向 **MCP (Model Context Protocol)** Server 的命令行调试、Schema 校验与自动化测试工具。

- **零运行时依赖**：纯 Python 标准库实现，支持 Python 3.9+。
- **stdio 与 Streamable HTTP** 传输（支持 JSON 与 SSE 响应、Mcp-Session-Id）。
- **Schema 校验**：检查协议响应与工具 inputSchema，并给出可操作的诊断与修复建议。
- **声明式测试套件**：支持 JSON 或 YAML，可输出 JSON 与 JUnit XML 报告，适合 CI。
- **延迟基准测试**：对单个工具进行多次调用并统计延迟分布。

## 安装

无需任何第三方依赖。在源码目录中：

    pip install .
    # 或者不安装，直接从源码运行：
    PYTHONPATH=src python -m mcp_tester --help

使用 [uv](https://docs.astral.sh/uv/)：

    uv venv && uv pip install .

## 快速开始

*target* 可以是 stdio 服务端命令，也可以是 http(s):// URL，传输方式会自动识别。

    # 查看本地 stdio 服务端
    mcp-tester inspect python3 tests/mock_server.py

    # 查看远程 HTTP 服务端
    mcp-tester inspect http://127.0.0.1:8000/mcp

    # 校验协议响应与所有工具 Schema（有错误时退出码为 1）
    mcp-tester validate python3 tests/mock_server.py
    mcp-tester validate python3 tests/mock_server.py --strict   # warning 也视为失败

    # 调用工具
    mcp-tester call "python3 tests/mock_server.py" echo --args '{"text": "hello"}' --validate-args

    # 基准测试
    mcp-tester bench python3 tests/mock_server.py echo --args '{"text": "hello"}' --iterations 50 --warmup 5

    # 生成并运行测试套件
    mcp-tester init mcp-tester.suite.yaml
    mcp-tester test examples/mock_suite.yaml --junit report.xml

## 命令

| 命令 | 说明 |
| --- | --- |
| inspect TARGET | 执行 initialize，并列出 tools、resources、prompts；显示协议版本、服务端信息、能力、耗时与校验结果 |
| validate TARGET [--strict] | 完整的协议与 Schema 校验；有 error 时退出码 1（--strict 时 warning 也算失败） |
| call TARGET TOOL [--args JSON] [--validate-args] | 调用工具，展示返回内容、耗时与返回格式校验 |
| bench TARGET TOOL [--args JSON] [--iterations N] [--warmup W] | 延迟统计：min、avg、p50、p95、max，成功/失败次数与耗时分布 |
| test SUITE [--json] [--junit PATH] [--strict] | 运行声明式 JSON/YAML 测试套件 |
| init [PATH] [--force] | 生成示例测试套件（路径以 .json 结尾则生成 JSON） |

连接类命令的通用选项：--timeout 秒数、--stdio（强制 stdio）、--env KEY=VALUE、--header "Key: Value"、--json。
所有子命令都支持 --json。若服务端参数以 - 开头，请放在 -- 之后：mcp-tester inspect -- python server.py --port 1。

### 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 测试或校验失败 |
| 2 | 连接错误、参数错误或测试套件文件无效 |

## 测试套件格式

    name: my suite
    server:
      command: [python3, server.py]   # 或 url: http://127.0.0.1:8000/mcp
      env: {LOG_LEVEL: debug}         # 仅 stdio
      headers: {Authorization: "Bearer ..."}   # 仅 HTTP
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

用例类型：handshake、ping、validate_schemas、list_tools、list_resources、list_prompts、call_tool、read_resource、get_prompt。

断言：protocol_version、server_name、tools_exist、tools_absent、resources_exist、prompts_exist、no_schema_errors、
max_schema_warnings、is_error、contains、not_contains、regex、not_regex、json_equals、json_contains、equals、max_ms、result_valid。

command 中的相对脚本路径若相对当前目录不存在，会相对套件文件所在目录解析。示例见 [examples/](examples/)。

内置 YAML 解析器支持映射、列表、普通/带引号字符串、数字、布尔、null、注释、流式集合和块标量（| 与 >），
不支持锚点、别名、标签和多文档。

## 校验内容

- JSON-RPC 2.0 信封（jsonrpc 版本、id、result/error 二选一、error 结构）。
- initialize 结果：protocolVersion、capabilities、serverInfo。
- tools/list、resources/list、prompts/list 字段合规性。
- 工具 inputSchema：必须为 type object，properties 必须为对象，required 中的字段必须存在于 properties；
  递归检查类型、enum、数组 items、数值/字符串/数组约束与正则。
- 面向 LLM 调用的 warning：缺少工具或属性 description、无法解析或外部的 $ref、嵌套过深。
- tools/call 参数与 inputSchema 的匹配（类型、必填、enum、范围、pattern、additionalProperties、anyOf/oneOf/allOf、本地 $ref），
  以及返回结构（content 数组、元素 type 与必填字段、isError）。

诊断分为 error / warning / info 三级，包含路径与修复建议。

## 开发

    python3 -m unittest discover -s tests -v
    PYTHONPATH=src python3 -m unittest discover -s tests -v

参见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可证

[MIT](LICENSE)
