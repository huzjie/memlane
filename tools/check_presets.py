#!/usr/bin/env python3
"""预设校验：确认 12 套 configs/presets/*.json 都合法且彼此有区分度。

为什么不只是"能不能 load"：

1. **权重必须和为 1**。和不为 1 时排序会整体偏移，表现为"某些场景
   明明命中了却排不到前面"——这种 bug 极难从现象反推。
2. **decay.floor 必须 < 1**。contract 里有 ``__post_init__`` 拦，
   但拦的是"运行时报错"，那时已经在生产里了。这里提前拦。
3. **预设之间要有区分度**。如果两套预设归一化后完全一样，
   那它们就是同一个东西的两份拷贝，只会让用户困惑。

用法：

    python tools/check_presets.py
    python tools/check_presets.py --json
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys

REQUIRED = ("name", "title", "description", "weights", "recall", "decay", "gc")
WEIGHT_KEYS = ("relevance", "decay", "claim")
DECAY_KINDS = ("exponential", "power", "step", "none")
STRATEGIES = ("hybrid", "recency", "claim_first")


def load_all(directory: str):
    out = []
    for path in sorted(glob.glob(os.path.join(directory, "*.json"))):
        with open(path, "r", encoding="utf-8") as fh:
            try:
                out.append((path, json.load(fh)))
            except json.JSONDecodeError as exc:
                out.append((path, {"__error__": str(exc)}))
    return out


def check_one(path: str, data: dict):
    problems = []

    if "__error__" in data:
        return [{"file": path, "field": "<json>", "why": data["__error__"]}]

    for key in REQUIRED:
        if key not in data:
            problems.append({"file": path, "field": key, "why": "缺少必需字段"})
    if problems:
        return problems

    w = data["weights"]
    if not isinstance(w, dict):
        problems.append({"file": path, "field": "weights", "why": "必须是对象"})
    else:
        missing = [k for k in WEIGHT_KEYS if k not in w]
        if missing:
            problems.append({"file": path, "field": "weights",
                             "why": "缺少 %s" % ", ".join(missing)})
        else:
            bad = [k for k in WEIGHT_KEYS
                   if not isinstance(w[k], (int, float)) or not 0 <= w[k] <= 1]
            if bad:
                problems.append({"file": path, "field": "weights",
                                 "why": "%s 必须是 [0,1] 的数" % ", ".join(bad)})
            total = sum(w[k] for k in WEIGHT_KEYS)
            if abs(total - 1.0) > 1e-6:
                problems.append({
                    "file": path, "field": "weights",
                    "why": "权重和为 %.4f，必须为 1.0"
                           "（否则排序整体偏移，命中项排不到前面）" % total})

    d = data["decay"]
    if not isinstance(d, dict):
        problems.append({"file": path, "field": "decay", "why": "必须是对象"})
    else:
        if d.get("kind") not in DECAY_KINDS:
            problems.append({"file": path, "field": "decay.kind",
                             "why": "必须是 %s 之一" % "/".join(DECAY_KINDS)})
        floor = d.get("floor", 0)
        if not isinstance(floor, (int, float)) or not 0 <= floor < 1:
            problems.append({
                "file": path, "field": "decay.floor",
                "why": "必须满足 0 <= floor < 1；等于 1 会让所有记忆"
                       "永远最相关，等于关掉了衰减"})
        hl = d.get("half_life_seconds", 0)
        if not isinstance(hl, (int, float)) or hl <= 0:
            # kind=none 时半衰期不参与计算，但契约仍要求为正数。
            # 这条规则曾经漏掉，导致 research_notes / pinned_prefs
            # 两个预设写了 0，加载时才炸 —— 而且报的是"半衰期必须为正"，
            # 看起来完全不像是 kind=none 的问题。
            problems.append({
                "file": path, "field": "decay.half_life_seconds",
                "why": "必须为正数（kind=none 也不例外，"
                       "填一个正的占位值如 31536000）"})

    r = data["recall"]
    if not isinstance(r, dict):
        problems.append({"file": path, "field": "recall", "why": "必须是对象"})
    else:
        if r.get("strategy") not in STRATEGIES:
            problems.append({"file": path, "field": "recall.strategy",
                             "why": "必须是 %s 之一" % "/".join(STRATEGIES)})
        ratio = r.get("claim_budget_ratio", 0)
        if not isinstance(ratio, (int, float)) or not 0 <= ratio <= 1:
            problems.append({"file": path, "field": "recall.claim_budget_ratio",
                             "why": "必须是 [0,1] 的数"})
        budget = r.get("budget_tokens", 0)
        if not isinstance(budget, int) or budget < 64:
            problems.append({
                "file": path, "field": "recall.budget_tokens",
                "why": "小于 64 的预算连一条完整记忆都放不下，"
                       "只会全部退化成截断"})

    g = data["gc"]
    if not isinstance(g, dict):
        problems.append({"file": path, "field": "gc", "why": "必须是对象"})
    else:
        if not isinstance(g.get("keep_recent_per_scope", 0), int):
            problems.append({"file": path, "field": "gc.keep_recent_per_scope",
                             "why": "必须是整数"})

    return problems


def signature(data: dict) -> tuple:
    """预设的可区分特征。用于发现"两份完全一样的预设"。"""
    w = data.get("weights", {})
    r = data.get("recall", {})
    d = data.get("decay", {})
    return (
        round(w.get("relevance", 0), 2), round(w.get("decay", 0), 2),
        round(w.get("claim", 0), 2),
        r.get("strategy"), r.get("budget_tokens"),
        round(r.get("claim_budget_ratio", 0), 2),
        d.get("kind"), d.get("half_life_seconds"), round(d.get("floor", 0), 2),
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="校验配置预设")
    ap.add_argument("--dir", default="configs/presets")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if not os.path.isdir(args.dir):
        print("找不到预设目录：%s" % args.dir, file=sys.stderr)
        return 2

    items = load_all(args.dir)
    if not items:
        print("❌ %s 下没有预设文件" % args.dir, file=sys.stderr)
        return 1

    problems = []
    names = {}
    for path, data in items:
        problems.extend(check_one(path, data))
        if "__error__" not in data:
            n = data.get("name", "")
            if n in names:
                problems.append({
                    "file": path, "field": "name",
                    "why": "预设名 %r 与 %s 重复" % (n, names[n])})
            names[n] = path

    # 区分度检查
    sigs = {}
    for path, data in items:
        if "__error__" in data:
            continue
        s = signature(data)
        if s in sigs:
            problems.append({
                "file": path, "field": "<signature>",
                "why": "与 %s 特征完全相同，两套预设等价，"
                       "留一份就够" % os.path.basename(sigs[s])})
        else:
            sigs[s] = path

    # ---- 端到端：每套预设都要能真的变成 RuntimeConfig ----
    #
    # 这一步是补上漏洞的关键：之前只校验 JSON 字段，结果预设里写着
    # 完整的嵌套结构，而 RuntimeConfig 根本没有对应字段，
    # 直到真正加载时才炸。静态校验永远发现不了"两份结构的形状不匹配"。
    try:
        import sys as _sys
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _root not in _sys.path:
            _sys.path.insert(0, _root)
        from memlane.runtime.config import RuntimeConfig
        for path, data in items:
            if "__error__" in data:
                continue
            try:
                cfg = RuntimeConfig.from_preset(data)
            except Exception as exc:            # noqa: BLE001
                problems.append({
                    "file": path, "field": "<load>",
                    "why": "无法转为运行时配置：%s: %s"
                           % (type(exc).__name__, exc)})
                continue
            # 转换后再反查一次：权重必须仍然和为 1
            total = cfg.w_relevance + cfg.w_decay + cfg.w_claim
            if abs(total - 1.0) > 1e-6:
                problems.append({
                    "file": path, "field": "weights",
                    "why": "转换后权重和为 %.4f" % total})
            if cfg.recall_budget <= 0:
                problems.append({
                    "file": path, "field": "recall.budget_tokens",
                    "why": "转换后 recall_budget=%s" % cfg.recall_budget})
    except ImportError:
        pass        # 单独跑工具时允许没有包

    if args.json:
        print(json.dumps({"count": len(items), "problems": problems},
                         ensure_ascii=False, indent=2))
        return 1 if problems else 0

    if problems:
        print("❌ 发现 %d 处问题：\n" % len(problems))
        for p in problems:
            print("  %s  [%s]" % (os.path.basename(p["file"]), p["field"]))
            print("      %s" % p["why"])
        return 1

    print("✅ 预设检查通过：%d 套，全部合法且互不等价" % len(items))
    for path, data in items:
        w = data["weights"]
        print("  · %-16s  rel=%.2f decay=%.2f claim=%.2f  %s/%d tok"
              % (data["name"], w["relevance"], w["decay"], w["claim"],
                 data["recall"]["strategy"], data["recall"]["budget_tokens"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
