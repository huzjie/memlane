"""工具面 —— MCP / HTTP 共用的「工具定义 + 调用实现」。

为什么把工具面单独抽出来：MCP 的 ``tools/list`` 与 HTTP 的 ``/tools``
必须返回同一份定义，否则接了两个入口的人会发现"同一个工具两边参数不一样"。
这类不一致极难查 —— 客户端不报错，只是参数没生效。

工具数量刻意只有 5 个。工具表本身就是上下文成本，
而且每多一个写入口，就多一条绕过仲裁的路径。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from ..contract.errors import ContractError
from ..contract.scope import Scope

# 工具定义。``input_schema`` 是 JSON Schema 子集，够 MCP 与 HTTP 共用。
TOOLS: List[Dict[str, Any]] = [
    {
        "name": "memory_recall",
        "description": (
            "在开始回答前调用，取回与当前话题相关的长期记忆。"
            "返回已确认事实（current claim）与相关原始记录，"
            "每条都带 why 说明它为什么被选中。查不到会返回空，这不是错误。"),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "当前话题或问题，越具体越好"},
                "scope": {"type": "string",
                          "description": "作用域 tenant/subject[/stream]"},
                "budget_tokens": {"type": "integer",
                                  "description": "上下文上限，默认 1200"},
                "limit": {"type": "integer", "description": "最多几条，默认 50"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_remember",
        "description": (
            "把用户这次说的重要信息写进长期记忆。"
            "写原文而不是你的总结 —— 系统会自己提炼事实并处理冲突。"
            "只在用户陈述了稳定的偏好/决策/约束时调用，闲聊不要写。"),
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "用户原话"},
                "scope": {"type": "string"},
                "role": {"type": "string", "enum": ["user", "assistant", "system"]},
                "idempotency_key": {
                    "type": "string",
                    "description": "重试时传同一个键，保证只写一次"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "memory_claims",
        "description": (
            "列出/查询已确认的事实。用于回答「我们之前定了什么」这类问题。"
            "只返回 current 值，所以不会自相矛盾。"),
        "input_schema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "prefix": {"type": "string",
                           "description": "key 前缀，如 pref / deploy / stack"},
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "memory_history",
        "description": (
            "一个事实 key 的全部世代。用于回答「这个是怎么改过来的」。"),
        "input_schema": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "scope": {"type": "string"},
            },
            "required": ["key"],
        },
    },
    {
        "name": "memory_trace",
        "description": (
            "一条记忆的来龙去脉：原文、来源、提炼出的事实。"
            "用户问「你怎么知道的」时用这个。"),
        "input_schema": {
            "type": "object",
            "properties": {"atom_id": {"type": "string"}},
            "required": ["atom_id"],
        },
    },
]

_BY_NAME = {t["name"]: t for t in TOOLS}


def describe_tools() -> List[Dict[str, Any]]:
    return TOOLS


def _scope(engine: Any, raw: str) -> Scope:
    return Scope.parse(raw) if raw else engine.scope()


def _require(args: Dict[str, Any], name: str) -> Any:
    if name not in args or args[name] in (None, ""):
        raise ContractError(
            "缺少必填参数 %s" % name,
            hint="工具定义里 required 列出的都要给")
    return args[name]


def call_tool(engine: Any, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """统一调用入口。返回 ``{"ok": bool, ...}``，不抛异常。

    为什么不抛：MCP 客户端把异常当成"工具坏了"，会重试或换工具；
    而"参数不对"应该是模型能读懂并改正的**结果**，不是崩溃。
    所以这里统一包成 ``ok=false + error + hint``。
    """
    if name not in _BY_NAME:
        return {"ok": False, "error": "未知工具 %s" % name,
                "hint": "可用：%s" % ", ".join(sorted(_BY_NAME))}
    try:
        if name == "memory_recall":
            return _recall(engine, args)
        if name == "memory_remember":
            return _remember(engine, args)
        if name == "memory_claims":
            return _claims(engine, args)
        if name == "memory_history":
            return _history(engine, args)
        if name == "memory_trace":
            return _trace(engine, args)
    except ContractError as exc:
        return {"ok": False, "error": exc.message, "hint": exc.hint}
    except Exception as exc:                    # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    return {"ok": False, "error": "未实现"}


def _recall(engine: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    q = str(_require(args, "query"))
    r = engine.recall(q, scope=_scope(engine, str(args.get("scope", ""))),
                      budget_tokens=int(args.get("budget_tokens")
                                        or engine.cfg.recall_budget),
                      limit=int(args.get("limit")
                                or engine.cfg.recall_limit))
    return {
        "ok": True,
        "rendered": r.render("markdown"),
        "items": [i.to_dict() for i in r.items],
        "claims": r.claims,
        "tokens_used": r.tokens_used,
        "truncated": r.truncated,
        # 空结果不是错误。显式告诉模型"系统里确实没有"，
        # 否则它会反复重试或编一个出来。
        "empty": r.count == 0 and not r.claims,
    }


def _remember(engine: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    text = str(_require(args, "text"))
    out = engine.remember(
        text, scope=_scope(engine, str(args.get("scope", ""))),
        role=str(args.get("role", "user")),
        idempotency_key=str(args.get("idempotency_key", "")))
    return {"ok": True, "summary": out.summary(),
            "seq": out.seq, "replay": out.replay,
            "claims": [{"key": c.key.key, "value": c.value}
                       for c in out.claims]}


def _claims(engine: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    scope = _scope(engine, str(args.get("scope", "")))
    items = engine.claims.list_current(
        scope, limit=int(args.get("limit", 100)),
        prefix=str(args.get("prefix", "")))
    return {"ok": True,
            "count": len(items),
            "claims": [{"key": c.key.key, "value": c.value,
                        "confidence": round(c.confidence, 3),
                        "updated_at": c.updated_at,
                        "atom_id": c.atom_id} for c in items],
            "empty": not items}


def _history(engine: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    scope = _scope(engine, str(args.get("scope", "")))
    rows = engine.reader.history(scope, str(_require(args, "key")))
    return {"ok": True, "count": len(rows), "history": rows,
            "empty": not rows}


def _trace(engine: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    data = engine.reader.trace(str(_require(args, "atom_id")))
    return {"ok": bool(data.get("found")), **data}
