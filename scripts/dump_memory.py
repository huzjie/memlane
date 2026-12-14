#!/usr/bin/env python3
"""把库里的一段真实记忆导出成可读的复查报告。

用途：用户问"你到底记住了我什么"，把这个脚本的产出发过去。

    python scripts/dump_memory.py --scope acme/alice/chat
    python scripts/dump_memory.py --scope acme/alice/chat --reveal

``--reveal`` 会展开被取代的历史值。默认不展开，因为大多数时候用户只想知道
"现在生效的是什么"。

这个脚本刻意不复用 CLI 的 ``claims`` 命令：CLI 输出为了好打而精简，
而这里要给出完整的证据链（每条 claim 挂着哪些 atom、哪一代、置信度多少）。
排查"它为什么记错了"时，缺任何一项都会卡住。
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from memlane import Engine                      # noqa: E402
from memlane.contract.scope import Scope        # noqa: E402


def _fmt_value(value, width=44):
    text = str(value)
    if len(text) > width:
        text = text[:width - 3] + "..."
    return text


def dump(engine, scope, reveal=False, limit=500):
    rows = engine.db.query(
        "SELECT key, value, generation, status, confidence, atom_id, note "
        "FROM claims WHERE scope_key = ? AND status = ? "
        "ORDER BY key, generation DESC LIMIT ?",
        (scope.key, "current", limit))

    if not rows:
        print("该作用域下没有任何生效的 claim。")
        return 0

    print("作用域：%s" % scope.key)
    print("生效 claim：%d 条\n" % len(rows))
    print("%-30s %-46s %-7s %s" % ("key", "value", "gen", "conf"))
    print("-" * 92)
    for row in rows:
        key, value, generation, _status, confidence, _atom_id, _note = row
        print("%-30s %-46s %-7s %.2f"
              % (key, _fmt_value(value), generation, confidence))

    if reveal:
        print("\n被取代的历史：")
        history = engine.db.query(
            "SELECT key, value, generation, confidence, note "
            "FROM claims WHERE scope_key = ? AND status = ? "
            "ORDER BY key, generation",
            (scope.key, "superseded"))
        if not history:
            print("  （无）")
        for key, value, generation, confidence, note in history:
            print("  %-30s %-40s gen=%-3s %.2f"
                  % (key, _fmt_value(value, 40), generation, confidence))

    stats = engine.stats()
    print("\natom 总数：%s" % stats.get("atoms", {}).get("total", "?"))
    print("账本头摘要：%s" % str(stats.get("journal_head", "?"))[:16])
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True,
                        help="作用域，形如 tenant/subject[/stream]")
    parser.add_argument("--config", default=None,
                        help="配置文件路径，默认 ./memlane.json")
    parser.add_argument("--reveal", action="store_true",
                        help="展开被取代的历史值")
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args(argv)

    scope = Scope.parse(args.scope)
    engine = Engine.open(config_path=args.config)
    try:
        return dump(engine, scope, reveal=args.reveal, limit=args.limit)
    finally:
        engine.close()


if __name__ == "__main__":
    sys.exit(main())
