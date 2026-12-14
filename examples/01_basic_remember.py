"""示例 01：三行跑起来。

演示最小闭环：初始化 → 写一条 → 召回。
输出的重点是「召回结果里带 why」——这是本项目和普通 RAG 最大的差别：
每一条被带回上下文的记忆都能解释「为什么选它」。
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="memlane_01_")
    with Engine.open(base_dir=workdir) as engine:
        scope = Scope.parse("acme/alice/dev")

        out = engine.remember(
            "部署只在周四，不要周一动生产。数据库用 PostgreSQL。",
            scope=scope)
        print("写入：%s" % out.summary())
        for c in out.claims:
            print("   · %-26s = %s" % (c.key.key, c.value))

        print()
        result = engine.recall("部署窗口是哪天", scope=scope)
        print(result.render())
        print()
        print("—— %d 条记录 / %d 条事实 / %d token" % (
            result.count, len(result.claims), result.tokens_used))
        for item in result.items:
            print("   %s  分数 %.3f  %s" % (item.atom_id[:14], item.score,
                                            item.why))


if __name__ == "__main__":
    main()
