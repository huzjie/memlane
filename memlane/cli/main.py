"""CLI 主入口。

子命令清单（每个都对应一个真实使用场景）：

    init        初始化一个记忆目录（配置文件 + 空库）
    remember    写入一条记忆
    recall      召回（渲染成可塞上下文的样子）
    claims      列出 / 查 / 回溯 current 事实
    history     一个 key 的全部世代
    trace       一条记忆的来龙去脉
    forget      显式遗忘（带理由）
    gc          容量回收（默认预演）
    session     会话对齐（checkpoint / close / list）
    ledger      账本 verify / replay / compact / anchor
    stats       容量画像
    doctor      自检
    eval        回放评测
    mcp         以 MCP stdio 服务方式运行
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

from ..contract.errors import MemlaneError
from ..contract.canon import stable_hash
from ..contract.scope import Scope
from ..contract.timeutil import iso_now
from ..runtime.config import (DEFAULT_CONFIG, RuntimeConfig, save_config,
                              load_config)
from ..runtime.engine import Engine

__version__ = "1.0.0"


def build_parser() -> argparse.ArgumentParser:
    """构造参数解析器。

    顶层与子命令**都**接受 ``--config/--scope/--json``。
    只放顶层的话用户必须写成 ``memlane --scope x remember ...``，
    而人的直觉永远是 ``memlane remember ... --scope x`` —— 实测第一次
    使用就撞上 ``unrecognized arguments``。子命令里的同名参数用
    ``SUPPRESS`` 默认值，这样没显式给就不会覆盖顶层已解析的值。
    """
    ap = argparse.ArgumentParser(
        prog="memlane",
        description="memlane —— 可溯源、可仲裁、可重放的智能体长期记忆层")
    ap.add_argument("--config", default="memlane.json",
                    help="配置文件路径（默认 ./memlane.json）")
    ap.add_argument("--scope", default="",
                    help="作用域，形如 tenant/subject[/stream]")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--version", action="version",
                    version="memlane %s" % __version__)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS,
                        help="配置文件路径（与顶层等价）")
    common.add_argument("--scope", default=argparse.SUPPRESS,
                        help="作用域，形如 tenant/subject[/stream]")
    common.add_argument("--json", action="store_true",
                        default=argparse.SUPPRESS, help="输出 JSON")

    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str, **kw: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], **kw)

    p = add("init", help="初始化记忆目录")
    p.add_argument("--dir", default=".")
    p.add_argument("--tenant", default="default")
    p.add_argument("--force", action="store_true")

    p = add("remember", help="写入一条记忆")
    p.add_argument("text", nargs="?", default="")
    p.add_argument("--file", default="", help="从文件读文本（- 表示 stdin）")
    p.add_argument("--role", default="user")
    p.add_argument("--kind", default="message")
    p.add_argument("--no-extract", action="store_true")
    p.add_argument("--idem", default="", help="幂等键")

    p = add("recall", help="召回记忆")
    p.add_argument("query", nargs="?", default="")
    p.add_argument("--budget", type=int, default=0)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--strategy", default="")
    p.add_argument("--style", default="markdown",
                   choices=("markdown", "plain", "json"))
    p.add_argument("--explain", action="store_true", help="显示每条的打分理由")

    p = add("claims", help="事实查询")
    p.add_argument("--prefix", default="", help="按 key 前缀过滤")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--atoms", action="store_true", help="显示支撑的 atom id")

    p = add("history", help="一个 key 的全部世代")
    p.add_argument("key")

    p = add("trace", help="一条记忆的来龙去脉")
    p.add_argument("atom_id")

    p = add("forget", help="显式遗忘")
    p.add_argument("atom_id")
    p.add_argument("--reason", required=True)

    p = add("gc", help="容量回收")
    p.add_argument("--apply", action="store_true", help="真的删除（默认只预演）")
    p.add_argument("--min-age-days", type=int, default=0)

    p = add("session", help="会话对齐")
    ssub = p.add_subparsers(dest="sact", required=True)
    c = ssub.add_parser("checkpoint", parents=[common])
    c.add_argument("--id", required=True)
    c.add_argument("--goal", required=True)
    c.add_argument("--done", action="append", default=[])
    c.add_argument("--next", default="")
    c = ssub.add_parser("close", parents=[common])
    c.add_argument("--id", required=True)
    c.add_argument("--summary", required=True)
    ssub.add_parser("list", parents=[common])

    p = add("ledger", help="账本")
    lsub = p.add_subparsers(dest="lact", required=True)
    for name in ("verify", "anchor", "gaps"):
        lsub.add_parser(name, parents=[common])
    r = lsub.add_parser("replay", parents=[common])
    r.add_argument("--apply", action="store_true")
    r.add_argument("--until", default="")
    cp = lsub.add_parser("compact", parents=[common])
    cp.add_argument("--apply", action="store_true")

    add("stats", help="容量画像")
    p = add("doctor", help="自检")
    p.add_argument("--quiet", action="store_true")

    p = add("eval", help="回放评测")
    p.add_argument("--cases", default="configs/eval-cases.json")

    add("mcp", help="以 MCP stdio 服务运行")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _dispatch(args)
    except MemlaneError as exc:
        print("❌ %s" % exc.with_hint(), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "init":
        return _cmd_init(args)

    engine = Engine.open(args.config)
    try:
        if args.cmd == "remember":
            return _cmd_remember(engine, args)
        if args.cmd == "recall":
            return _cmd_recall(engine, args)
        if args.cmd == "claims":
            return _cmd_claims(engine, args)
        if args.cmd == "history":
            return _cmd_history(engine, args)
        if args.cmd == "trace":
            return _cmd_trace(engine, args)
        if args.cmd == "forget":
            return _cmd_forget(engine, args)
        if args.cmd == "gc":
            return _cmd_gc(engine, args)
        if args.cmd == "session":
            return _cmd_session(engine, args)
        if args.cmd == "ledger":
            return _cmd_ledger(engine, args)
        if args.cmd == "stats":
            return _cmd_stats(engine, args)
        if args.cmd == "doctor":
            return _cmd_doctor(engine, args)
        if args.cmd == "eval":
            return _cmd_eval(engine, args)
        if args.cmd == "mcp":
            from ..bridges.mcp_stdio import serve
            return serve(engine)
    finally:
        engine.close()
    return 1


# ---------------------------------------------------------------------------
# 各子命令
# ---------------------------------------------------------------------------

def _scope_of(engine: Engine, args: argparse.Namespace) -> Scope:
    if getattr(args, "scope", ""):
        return Scope.parse(args.scope)
    return engine.scope()


def _cmd_init(args: argparse.Namespace) -> int:
    base = os.path.abspath(args.dir)
    os.makedirs(base, exist_ok=True)
    cfg_path = os.path.join(base, "memlane.json")
    if os.path.exists(cfg_path) and not args.force:
        print("配置已存在：%s（用 --force 覆盖）" % cfg_path)
        return 0
    cfg = RuntimeConfig(**DEFAULT_CONFIG.__dict__)
    cfg.tenant = args.tenant
    cfg.instance_id = "%s-%s" % (os.path.basename(base) or "memlane",
                                 stable_hash(base)[:8])
    save_config(cfg, cfg_path)
    engine = Engine.open(cfg_path, base_dir=base)
    st = engine.stats()
    engine.close()
    print("✅ 已初始化：%s" % base)
    print("   配置 %s" % cfg_path)
    print("   库   %s（schema v%d）" % (st["db_path"], st["schema_version"]))
    print("   账本 %s" % st["journal_path"])
    print("\n下一步：memlane remember '部署只在周四'")
    return 0


def _read_text(args: argparse.Namespace) -> str:
    if args.file:
        if args.file == "-":
            return sys.stdin.read()
        with open(args.file, "r", encoding="utf-8") as f:
            return f.read()
    return args.text


def _cmd_remember(engine: Engine, args: argparse.Namespace) -> int:
    text = _read_text(args)
    if not text.strip():
        print("❌ 没有可写入的文本（给位置参数或 --file）", file=sys.stderr)
        return 2
    out = engine.remember(
        text, scope=_scope_of(engine, args), role=args.role, kind=args.kind,
        extract=False if args.no_extract else None,
        idempotency_key=args.idem)
    if args.json:
        print(json.dumps(out.to_dict(), ensure_ascii=False, indent=2))
        return 0
    print("✅ %s" % out.summary())
    for c in out.claims:
        print("   · %-28s = %s" % (c.key.key, c.value))
    if out.journal_error:
        print("   ⚠ 账本：%s" % out.journal_error)
    return 0


def _cmd_recall(engine: Engine, args: argparse.Namespace) -> int:
    kw: Dict[str, Any] = {}
    if args.budget:
        kw["budget_tokens"] = args.budget
    if args.limit:
        kw["limit"] = args.limit
    if args.strategy:
        kw["strategy"] = args.strategy
    r = engine.recall(args.query, scope=_scope_of(engine, args), **kw)
    if args.json:
        print(json.dumps(r.to_dict(), ensure_ascii=False, indent=2))
        return 0
    body = r.render(style=args.style)
    if not body.strip():
        print("（没有召回到记忆）")
        return 0
    print(body)
    print()
    print("—— %d 条记录 / %d 条事实 / %d/%d token / %.1fms%s" % (
        r.count, len(r.claims), r.tokens_used, r.budget_tokens,
        r.elapsed_ms, "（已截断）" if r.truncated else ""))
    if args.explain:
        print()
        for i in r.items:
            print("  %-18s %.3f  %s" % (i.atom_id[:16], i.score, i.why))
        for d in r.dropped:
            print("  丢弃 %-16s %s" % (d["atom_id"][:16], d["reason"]))
    return 0


def _cmd_claims(engine: Engine, args: argparse.Namespace) -> int:
    scope = _scope_of(engine, args)
    items = engine.claims.list_current(scope, limit=args.limit,
                                       prefix=args.prefix)
    if args.json:
        print(json.dumps([c.to_dict() for c in items], ensure_ascii=False,
                         indent=2))
        return 0
    if not items:
        print("（没有 current 事实）")
        return 0
    width = max(len(c.key.key) for c in items)
    for c in items:
        line = "%-*s  %s" % (width, c.key.key, c.value)
        if args.atoms and c.atom_id:
            line += "   ← %s" % c.atom_id[:16]
        print(line)
    return 0


def _cmd_history(engine: Engine, args: argparse.Namespace) -> int:
    scope = _scope_of(engine, args)
    rows = engine.reader.history(scope, args.key)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("（该 key 没有历史）")
        return 0
    for row in rows:
        mark = {"current": "●", "superseded": "○",
                "retracted": "✕"}.get(row["status"], "?")
        print("%s %s  %-10s  %s%s" % (
            mark, row["updated_at"][:19], row["status"], row["value"],
            "  # " + row["note"] if row.get("note") else ""))
    return 0


def _cmd_trace(engine: Engine, args: argparse.Namespace) -> int:
    data = engine.reader.trace(args.atom_id)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if not data.get("found"):
        print("❌ 找不到 atom：%s" % args.atom_id, file=sys.stderr)
        return 1
    a = data["atom"]
    print("atom   %s" % a["id"])
    print("时间   %s" % a["created_at"])
    print("来源   %s / %s / %s" % (a["source"]["kind"], a["source"]["ref"],
                                  a["source"]["trace"] or "-"))
    print("状态   %s" % a["status"])
    print("正文   %s" % (a["text"] or "（已清空）"))
    if data["tags"]:
        print("标签   %s" % ", ".join(t for t, _w in data["tags"]))
    print()
    if not data["claims"]:
        print("（这条记录没有提炼出事实）")
    for c in data["claims"]:
        print("claim  %-28s = %-16s [%s] conf=%.2f" % (
            c["key"], c["value"], c["status"], c["confidence"]))
    return 0


def _cmd_forget(engine: Engine, args: argparse.Namespace) -> int:
    ok = engine.gc.forget(args.atom_id, args.reason, requested_by="cli")
    print("✅ 已遗忘 %s（正文清空，骨架与 digest 保留）" % args.atom_id
          if ok else "❌ 未找到 %s" % args.atom_id)
    return 0 if ok else 1


def _cmd_gc(engine: Engine, args: argparse.Namespace) -> int:
    if args.min_age_days:
        engine.cfg.gc_min_age_days = args.min_age_days
    report = engine.gc.run(_scope_of(engine, args),
                           dry_run=not args.apply)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0
    print(report.summary())
    for d in report.details:
        print("   候选 %s  年龄 %d 天  %d 字" % (
            d["atom_id"][:16], d["age_days"], d["chars"]))
    if report.dry_run and report.candidates:
        print("\n这是预演。确认无误后加 --apply 真正执行。")
    return 0


def _cmd_session(engine: Engine, args: argparse.Namespace) -> int:
    s = engine.session(_scope_of(engine, args))
    if args.sact == "checkpoint":
        st = s.checkpoint(args.id, args.goal, args.done, args.next)
        print(st.summary())
        return 0
    if args.sact == "close":
        out = s.close(args.id, args.summary)
        print(json.dumps(out, ensure_ascii=False, indent=2)
              if args.json else
              ("✅ 会话已关闭并沉淀（%d 轮）" % out.get("turns", 0)
               if out.get("closed") else "❌ %s" % out.get("reason")))
        return 0
    rows = s.list_open()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("（没有打开的会话）")
    for r in rows:
        print("%-24s 第 %-3d 轮  %s" % (r["session_id"], r["turn"],
                                        r["goal"][:40]))
    return 0


def _cmd_ledger(engine: Engine, args: argparse.Namespace) -> int:
    from ..ledger.chain import ChainVerifier, anchor_digest
    from ..ledger.replay import Replayer, cover_ratio
    from ..ledger.rotate import compact_journal

    if args.lact == "verify":
        rep = engine.verify_ledger()
        print(("✅ " if rep.ok else "❌ ") + rep.summary())
        for p in rep.problems[:10]:
            print("   · %s" % p)
        return 0 if rep.ok else 1

    if args.lact == "replay":
        rp = Replayer(engine.journal)
        if not args.apply:
            plan = rp.plan(args.until)
            print(plan.summary())
            for c in plan.conflicts[:10]:
                print("   冲突：%s" % c)
            print("\n这是预演。确认后加 --apply 执行重放。")
            return 0
        out = rp.apply(engine.atoms, engine.claims, engine.index, args.until)
        print(out.summary())
        for e in out.errors[:10]:
            print("   · %s" % e)
        return 0 if not out.errors else 1

    if args.lact == "compact":
        folder = os.path.dirname(engine.cfg.journal_path)
        rep = compact_journal(folder, dry_run=not args.apply)
        print(rep.summary())
        return 0

    if args.lact == "anchor":
        rep = ChainVerifier(engine.journal).verify(strict_seq=False)
        head = ChainVerifier(engine.journal).head_digest()
        print("head=%s anchors=%s" % (head[:16], anchor_digest(rep, head)))
        return 0

    if args.lact == "gaps":
        gaps = engine.receipts.gaps()
        if not gaps:
            print("✅ 无缺号")
        for a, b in gaps:
            print("缺号区间：%d..%d" % (a, b))
        return 0
    return 1


def _cmd_stats(engine: Engine, args: argparse.Namespace) -> int:
    from ..evals.metrics import compute_metrics, health_verdict
    st = engine.stats()
    m = compute_metrics(engine)
    if args.json:
        print(json.dumps({"stats": st, "metrics": m.to_dict()},
                         ensure_ascii=False, indent=2))
        return 0
    print(m.table())
    print()
    print("库 %s" % st["db_path"])
    print("账本 %s（%.1f KB）" % (st["journal_path"],
                                st["journal_bytes"] / 1024.0))
    print()
    print("结论：%s" % health_verdict(m))
    return 0


def _cmd_doctor(engine: Engine, args: argparse.Namespace) -> int:
    # 自检层是"可选插件"：runtime 不认识它，需要 CLI 主动把注册表填满。
    # 这条 import 必须留在这里（而不是 engine 里），否则依赖方向就倒了。
    from ..evals import checks as _checks       # noqa: F401
    results = engine.doctor()
    if args.json:
        print(json.dumps([{"name": r.name, "ok": r.ok, "detail": r.detail}
                          for r in results], ensure_ascii=False, indent=2))
        return 0 if all(r.ok for r in results) else 1
    if not args.quiet:
        for r in results:
            print(r.line())
    passed = sum(1 for r in results if r.ok)
    print("\n%d/%d 通过" % (passed, len(results)))
    if passed != len(results):
        print("\n失败项的处理建议：")
        for r in results:
            if not r.ok and r.hint:
                print("  · %s → %s" % (r.name, r.hint))
        return 1
    return 0


def _cmd_eval(engine: Engine, args: argparse.Namespace) -> int:
    from ..evals.suite import load_cases, run_suite, suite_summary
    path = args.cases
    if not os.path.exists(path):
        print("❌ 找不到评测文件：%s" % path, file=sys.stderr)
        return 2
    cases = load_cases(path)
    results = run_suite(engine, cases)
    for r in results:
        print(r.line())
    print("\n%s" % suite_summary(results))
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
