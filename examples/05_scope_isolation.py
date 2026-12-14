"""示例 05：作用域隔离。

记忆系统最严重的漏洞是「串味」。本示例用三个作用域模拟
同一租户下两个用户 + 一个共享空间，然后验证四件事：

1. 各自的记忆互相看不到
2. 同一个词在不同作用域里召回不同结果
3. claim 也不跨作用域
4. 共享作用域能看到所有人写进去的（显式写进共享空间）
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope
from memlane.contract.claim import ClaimKey


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="memlane_05_")
    with Engine.open(base_dir=workdir) as engine:
        alice = Scope.parse("acme/alice/dev")
        bob = Scope.parse("acme/bob/dev")
        team = Scope.parse("acme/team/shared")

        engine.remember("alice 的部署窗口是周四，密钥在 1password 里。",
                        scope=alice)
        engine.remember("bob 的部署窗口是周二，用 vault 管密钥。",
                        scope=bob)
        engine.remember("团队共享：发版必须提前一天在群里通知。",
                        scope=team)

        for who, sc in (("alice", alice), ("bob", bob), ("team", team)):
            r = engine.recall("部署 密钥", scope=sc, budget_tokens=400)
            print("%-6s 召回 %d 条：" % (who, r.count))
            for it in r.items:
                print("        %s" % it.text[:40])
            print()

        engine.set_claim("deploy.window", "thursday", alice)
        engine.set_claim("deploy.window", "tuesday", bob)
        print("同一 key 在两个作用域里各自独立：")
        for who, sc in (("alice", alice), ("bob", bob)):
            cur = engine.claims.current(ClaimKey(sc, "deploy.window"))
            print("  %-6s -> %s" % (who, cur.value))

        print()
        print("越权检查：bob 用 alice 的搜索词，拿不到 alice 的内容")
        r = engine.recall("1password", scope=bob)
        hit = any("1password" in i.text for i in r.items)
        print("  结果：%s" % ("泄漏了！" if hit else "未泄漏（正确）"))


if __name__ == "__main__":
    main()
