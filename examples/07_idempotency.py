"""示例 07：幂等与去重。

agent 调工具走 HTTP，超时重试是常态。没有幂等键的后果是
「用户说了一次，记忆写了两条」，检索时重复占预算。

本示例演示三种情况：

1. 同一个幂等键重发 → 只写一条（这是重试）
2. 同一句话不同时间 → 写两条（这是用户真的说了两次）
3. 显式指定幂等键 → 完全由调用方控制
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="memlane_07_")
    with Engine.open(base_dir=workdir) as engine:
        scope = Scope.parse("acme/alice/dev")

        print("1) 重试：同一个幂等键发两次")
        a = engine.remember("部署只在周四。", scope=scope,
                            idempotency_key="req-001")
        b = engine.remember("部署只在周四。", scope=scope,
                            idempotency_key="req-001")
        print("   第一次 seq=%d replay=%s" % (a.seq, a.replay))
        print("   第二次 seq=%d replay=%s" % (b.seq, b.replay))
        print("   atom 总数=%d（期望 1）" % engine.atoms.count(scope))

        print()
        print("2) 用户真的说了两次：同一句话不同时间")
        engine.remember("记得帮我看看构建日志。", scope=scope,
                        created_at="2026-12-01T09:00:00Z")
        engine.remember("记得帮我看看构建日志。", scope=scope,
                        created_at="2026-12-08T09:00:00Z")
        print("   atom 总数=%d（期望 3）" % engine.atoms.count(scope))

        print()
        print("3) 调用方自制幂等键（业务主键）")
        for once in (True, True, False):
            key = "ticket-%s" % ("A1" if once else "A2")
            out = engine.remember("工单 A1 的结论：回滚到 v1.2.3。",
                                  scope=scope, idempotency_key=key)
            print("   key=%-12s seq=%d replay=%s" % (key, out.seq, out.replay))

        print()
        print("结论：幂等键是调用方的责任，默认值只挡得住「同一个包重发」。")


if __name__ == "__main__":
    main()
