"""最小 MCP stdio 服务。

MCP 的 stdio 传输是「一行一条 JSON-RPC 2.0 消息」，没有 Content-Length
头（那是 LSP 的做法）。搞错会表现为"客户端连上但一直不收消息"。

实现四个方法就够跑通：

    initialize            握手，返回 tools 能力
    notifications/initialized  客户端通知，**不能回包**（回了算协议错误）
    tools/list            工具定义
    tools/call            调用

刻意不做的：resources / prompts / sampling。多一个能力就多一套
客户端兼容性坑，而记忆层只需要工具。
"""

from __future__ import annotations

import json
import sys
import traceback
from typing import Any, Dict, Optional

from ..contract.errors import ContractError
from .surface import call_tool, describe_tools

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "memlane", "version": "1.0.0"}


def _ok(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id: Any, code: int, message: str,
         data: Optional[Any] = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


def handle(engine: Any, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理一条消息。返回 None 表示"不回包"（通知类）。

    注释里的两个坑都真实踩过：
    - 给 notification 回包 → 客户端判断协议错误并断开
    - 用 ``message.get("id")`` 判断是否为通知 → id=0 的合法请求被当成通知
    """
    if not isinstance(message, dict):
        return _err(None, -32600, "消息必须是对象")
    if message.get("jsonrpc") != "2.0":
        return _err(message.get("id"), -32600, "只支持 jsonrpc 2.0")

    method = message.get("method", "")
    is_notification = "id" not in message
    msg_id = message.get("id")

    if is_notification:
        # notifications/* 一律不回包
        return None

    try:
        if method == "initialize":
            return _ok(msg_id, {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "长期记忆层。回答涉及用户偏好/决策/事实之前先调 "
                    "memory_recall；用户陈述稳定偏好或决策时调 memory_remember。"
                    "recall 返回空表示系统里确实没有，不要编造。"),
            })

        if method == "tools/list":
            return _ok(msg_id, {"tools": describe_tools()})

        if method == "tools/call":
            params = message.get("params") or {}
            name = params.get("name", "")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                return _err(msg_id, -32602, "arguments 必须是对象")
            result = call_tool(engine, name, args)
            # MCP 的 tools/call 结果统一是 content 数组 + isError
            text = json.dumps(result, ensure_ascii=False, indent=2)
            return _ok(msg_id, {
                "content": [{"type": "text", "text": text}],
                "isError": not result.get("ok", False),
            })

        if method == "ping":
            return _ok(msg_id, {})

        return _err(msg_id, -32601, "未知方法 %s" % method)
    except ContractError as exc:
        return _err(msg_id, -32602, exc.message, {"hint": exc.hint})
    except Exception as exc:                    # noqa: BLE001
        return _err(msg_id, -32603, "%s: %s" % (type(exc).__name__, exc),
                    {"trace": traceback.format_exc()[-1500:]})


def serve(engine: Any, stdin: Any = None, stdout: Any = None) -> int:
    """主循环。逐行读、逐行写。

    写完必须 ``flush``：stdio 默认块缓冲，不 flush 的话客户端
    看到的是一段沉默，然后进程退出时才一次性收到全部响应。
    """
    fin = stdin or sys.stdin
    fout = stdout or sys.stdout
    for line in fin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError as exc:
            resp = _err(None, -32700, "解析失败：%s" % exc)
            fout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            fout.flush()
            continue
        resp = handle(engine, message)
        if resp is None:
            continue
        fout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        fout.flush()
    return 0
