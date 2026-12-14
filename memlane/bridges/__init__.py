"""bridges 层 —— 对外接口。

只有两个，因为每多一个出口，就多一处「绕过契约层直接拼字段」的机会。

- ``mcp_stdio``  给 agent 用的 MCP stdio 服务（JSON-RPC 2.0，单行一行一消息）
- ``http``       给服务端/多语言客户端用的最小 HTTP 接口

两者都只做三件事：解析参数 → 调 Engine → 返回结构化结果。
任何业务判断都不许出现在这里，否则 CLI 与 MCP 的行为会分叉。
"""

from __future__ import annotations

from .surface import TOOLS, call_tool, describe_tools

__all__ = ["TOOLS", "call_tool", "describe_tools"]
