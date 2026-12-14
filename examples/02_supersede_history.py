"""示例 02：事实被改写时，历史不会消失。

这是整个项目最重要的一条性质。演示三件事：

1. 同一个 key 只有一条 current
2. 旧值标 superseded，不是删除
3. history() 能看到完整世代，并说清「从什么改成什么」
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope
from memlane.contract.claim import ClaimKey


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="memlane_02_")
    with Engine.open(base_dir=workdir) as engine:
        scope = Scope.parse("acme/alice/dev")
        key = ClaimKey(scope, "deploy.window")

        for text in ("部署只在周四。",
                     "改一下，部署改到周二。",
                     "算了，还是周五吧。"):
            out = engine.remember(text, scope=scope)
            cur = engine.claims.current(key)
            print("%-28s -> current=%s（取代 %d 条）" % (
                text, cur.value, out.claims_superseded))

        print()
        print("完整世代（最新在前）：")
        for c in engine.claims.history(key):
            mark = "*" if c.status == "current" else "o"
            print("  %s %-19s %-10s %s" % (mark, c.updated_at, c.status,
                                           c.value))

        print()
        print("回答「当时是怎么定的」：")
        hist = engine.claims.history(key)
        for i in range(len(hist) - 1):
            print("  %s -> %s（%s）" % (hist[i + 1].value, hist[i].value,
                                       hist[i].updated_at[:10]))


if __name__ == "__main__":
    main()
