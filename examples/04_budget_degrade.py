"""示例 04：预算与降级。

召回最容易做错的地方不是排序，是**预算拼装**。

第一版实现是「超预算就整条丢掉」，结果 800 token 预算只给了 2 条，
用户以为系统里只有这点记忆。现在的做法是三档降级：

1. 全文放得下 → 放全文
2. 放不下 → 只放命中句
3. 还放不下 → 按剩余预算截断，并在 why 里标「已压缩」

本示例用同一批记忆，跑三档预算，打印实际消耗与降级情况。
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope

TEXTS = [
    "部署只在周四，不要周一动生产。这是上个季度踩过坑之后定的。",
    "数据库用 PostgreSQL 16，连接池上限 40，慢查询阈值 500ms。",
    "回复尽量简洁，不要长篇大论。结论先给，再说理由。",
    "测试必须跑 pytest -q 才能提交，CI 里会再跑一遍覆盖率。",
    "日志统一用 JSONL，短键，单行不超过 4KB。",
    "周报每周五下午三点点前发出，抄送直属上级和项目 PM。",
]


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="memlane_04_")
    with Engine.open(base_dir=workdir) as engine:
        scope = Scope.parse("acme/alice/dev")
        for t in TEXTS:
            engine.remember(t, scope=scope)

        print("共写入 %d 条记忆\n" % len(TEXTS))
        for budget in (2000, 600, 200, 80):
            r = engine.recall("部署 数据库 测试 日志", scope=scope,
                              budget_tokens=budget)
            print("预算 %-5d 命中 %d 条 / %d token / 截断=%s / 丢弃 %d 条" % (
                budget, r.count, r.tokens_used, r.truncated, len(r.dropped)))
            for it in r.items:
                flag = "压缩" if "已压缩" in it.why else "全文"
                print("   [%s] %3d tok  %s" % (flag, it.tokens,
                                               it.text[:34].replace("\n", " ")))
            for d in r.dropped[:3]:
                print("   [丢弃] %s（%s）" % (d["atom_id"][:14], d["reason"]))
            print()


if __name__ == "__main__":
    main()
