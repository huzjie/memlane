"""示例 08：会话对齐与漂移检测。

记忆系统最危险的状态不是「记错」，是**漂移**：agent 以为任务在阶段 3，
用户认为还在阶段 2，双方各自基于不同前提推进。

会话层用「复述三件事」把它变成可检测事件：

    每次 checkpoint：目标 / 已完成 / 下一步

三句话对不上就报警。本示例演示正常推进与三种漂移。
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope


def main() -> None:
    workdir = tempfile.mkdtemp(prefix="memlane_08_")
    with Engine.open(base_dir=workdir) as engine:
        scope = Scope.parse("acme/alice/dev")
        s = engine.session(scope)

        print("正常推进：")
        steps = [
            ("修登录超时", ["定位到 auth.py 的锁等待"], "加重试"),
            ("修登录超时", ["定位到 auth.py 的锁等待", "改了重试逻辑"], "补测试"),
            ("修登录超时", ["定位到 auth.py 的锁等待", "改了重试逻辑",
                            "补了两个单测"], "发版"),
        ]
        for goal, done, nxt in steps:
            st = s.checkpoint("sess-1", goal, done, nxt)
            print("  第 %d 轮  %s" % (st.turn, st.summary()))

        print()
        print("漂移 1：目标被换掉")
        st = s.checkpoint("sess-1", "改成做报表", steps[-1][1], "出图")
        print("  %s" % st.summary())

        print()
        print("漂移 2：已完成清单变少（说明它忘了做过什么）")
        st = s.checkpoint("sess-1", "改成做报表", [], "出图")
        print("  %s" % st.summary())

        print()
        print("漂移事件本身会写进记忆，下次开会话能看到：")
        r = engine.recall("漂移", scope=scope)
        for it in r.items:
            print("  · %s" % it.text[:60])

        print()
        out = s.close("sess-1", "本轮结论：登录超时已修，等发版窗口。")
        print("关会话：%s" % ("已沉淀" if out["closed"] else out.get("reason")))


if __name__ == "__main__":
    main()
