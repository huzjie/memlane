#!/usr/bin/env python3
"""示例 09：四条衰减曲线，以及"为什么不能只有一种"。

记忆系统的排序里，衰减是唯一一个**必须可配置**的项。原因很直接：
不同场景对"多久算旧"的直觉相差三个数量级。

    | 场景       | 合理半衰期 | 理由                             |
    |------------|------------|----------------------------------|
    | 客服工单   | 3 天       | 工单生命周期通常一周内            |
    | 编码助手   | 1 天       | 技术选型天天变，昨天的框架今天弃了 |
    | 个人偏好   | 永不衰减   | 称呼、语言、时区不该"过期"        |
    | 研究笔记   | 一个季度   | 资料价值几乎不随时间掉            |

只有一种曲线，就必然在三个场景里做错。这个示例把四条曲线画成
可读的表格，让"选哪条"变成看图决定，而不是拍脑袋。

跑法：python examples/09_decay_curves.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane.contract.decay import Decay                   # noqa: E402

DAY = 86400


def bar(score: float, width: int = 30) -> str:
    n = int(round(score * width))
    return "█" * n + "·" * (width - n)


def main() -> None:
    print("=== 1. 四条曲线在同一组时间点上的得分 ===\n")

    points = [
        ("1 小时", 3600),
        ("1 天", DAY),
        ("3 天", 3 * DAY),
        ("1 周", 7 * DAY),
        ("1 月", 30 * DAY),
        ("3 月", 90 * DAY),
        ("1 年", 365 * DAY),
    ]

    curves = [
        ("exponential 半衰 3 天", Decay("exponential", 3 * DAY, 0.02)),
        ("power      半衰 90 天", Decay("power", 90 * DAY, 0.10)),
        ("step       半衰 7 天", Decay("step", 7 * DAY, 0.05)),
        ("none       不衰减", Decay("none", 365 * DAY, 0.30)),
    ]

    header = "  %-10s" % "年龄"
    for name, _ in curves:
        header += " %-22s" % name.split()[0]
    print(header)
    print("  「 + 」-" * (10 + 23 * len(curves)))

    for label, age in points:
        row = "  %-10s" % label
        for _, d in curves:
            row += " %-22s" % ("%.3f %s" % (d.score(age), bar(d.score(age), 12)))
        print(row)

    print("\n=== 2. 指数 vs 幂律：差别在长尾 ===\n")
    exp3 = Decay("exponential", 3 * DAY, 0.0)
    pow90 = Decay("power", 90 * DAY, 0.0)
    print("  年龄        指数(半衰3天)   幂律(半衰90天)   倍数差")
    for label, age in points:
        e, p = exp3.score(age), pow90.score(age)
        ratio = (p / e) if e > 1e-9 else float("inf")
        print("  %-10s  %.5f        %.5f        %6.1fx"
              % (label, e, p, ratio))
    print("\n  解读：一年后指数曲线几乎归零，幂律还剩 %.1f%%。"
          % (pow90.score(365 * DAY) * 100))
    print("  这正是「研究笔记」和「客服工单」不能用同一条曲线的原因：")
    print("  前者要的是「一年前的资料仍然可能相关」，后者要的是「一周前的抱怨别再提」。")

    print("\n=== 3. floor 的作用：不让老记忆彻底消失 ===\n")
    print("  score = max(curve(age), floor)")
    print("  floor 不是「保底分数」，是「排序下限」——它不改变返回与否，只改变顺序。\n")
    for floor in (0.0, 0.05, 0.20, 0.50):
        d = Decay("exponential", 7 * DAY, floor)
        print("  floor=%.2f  1年后=%.3f  3年后=%.3f  10年后=%.3f"
              % (floor, d.score(365 * DAY), d.score(3 * 365 * DAY),
                 d.score(10 * 365 * DAY)))
    print("\n  注意 floor 必须 < 1。等于 1 意味着所有记忆永远等分，")
    print("  衰减被彻底关掉 —— Decay 的 __post_init__ 会直接拒绝这种配置。")

    print("\n=== 4. step 曲线：人为划档 ===\n")
    st = Decay("step", 7 * DAY, 0.05)
    print("  step 的设计是「一刀切」：半衰期之内满分，之后按档位掉。")
    for label, age in points:
        print("    %-8s -> %.3f" % (label, st.score(age)))
    print("\n  适用场景：SLA 型记忆（「本月有效」「本季度有效」），")
    print("  因为这类事实的「有效性」本来就是分档的，没有渐变可言。")

    print("\n=== 5. 预设：六档开箱可用 ===\n")
    try:
        names = ["pinned", "slow", "normal", "fast", "ephemeral", "static"]
        for n in names:
            try:
                d = Decay.preset(n)
                print("  %-10s kind=%-12s half_life=%-9s floor=%.2f"
                      % (n, d.kind, "%ds" % d.half_life_seconds, d.floor))
            except Exception as exc:              # noqa: BLE001
                print("  %-10s (无此预设：%s)" % (n, exc))
    except AttributeError:
        print("  （当前版本没有 preset 快捷方法，直接用构造器）")

    print("\n=== 6. 为什么衰减只影响排序，不影响是否返回 ===\n")
    print("  这是个刻意的设计选择。另一种做法是「分数低于阈值就不返回」，")
    print("  听起来更省预算，但会导致一个隐蔽故障：")
    print("  `` 用户三周前说过「我对花生过敏」，今天问「这个能吃吗」 —— ")
    print("     衰减后分数很低，被过滤掉，模型回答「可以吃」。 ``")
    print("  这是灾难性的。所以：")
    print("    · 衰减决定「排多前」")
    print("    · 预算决定「装多少」")
    print("    · 相关性决定「要不要」")
    print("  三者分开，才可能出现「低分但救命」的记忆被正确召回。")

    print("\n=== 7. 实测：同一批记忆，两套曲线下的排序差异 ===\n")
    import tempfile
    import shutil
    from memlane import Engine, Scope
    from memlane.contract.atom import make_atom
    from memlane.contract.timeutil import iso_now, shift

    d_tmp = tempfile.mkdtemp(prefix="memlane-ex09-")
    eng = Engine.open(None, base_dir=d_tmp)
    try:
        sc = Scope.parse("acme/alice")
        # 直接造"不同年龄"的原子，绕过 remember 的"现在"时间。
        # 用 make_atom 而不是手写 INSERT：字段名会随 schema 漂移，
        # 手写 SQL 在示例里最容易变成"半年后跑不通"的那种代码。
        ages = [(1, "今天说的：部署改到周三"),
                (7, "一周前：数据库用 PostgreSQL"),
                (90, "三个月前：服务端口 8080"),
                (365, "一年前：项目叫 atlas")]
        for days, text in ages:
            atom = make_atom(sc, text,
                             created_at=shift(iso_now(), seconds=-days * DAY))
            eng.atoms.insert(atom)
            # ⚠️ 关键一步：直接插 atom 不会自动建倒排索引。
            # 正常路径走 remember()，它内部会 index()；绕过 remember 就必须
            # 自己补，否则 recall 永远返回空 —— 而且不报错，只是"什么都想不起来"。
            eng.index.index(atom.id, sc, text)

        for curve_name, decay in (("指数半衰7天", Decay("exponential", 7 * DAY, 0.02)),
                                  ("幂律半衰90天", Decay("power", 90 * DAY, 0.10))):
            eng.cfg.decay = decay
            r = eng.recall("部署 数据库 端口 项目", scope=sc, budget_tokens=600)
            print("  曲线：%s" % curve_name)
            for i, item in enumerate(r.items, 1):
                print("    %d. %.3f  %s" % (i, item.score, item.text[:34]))
            print()
    finally:
        eng.close()
        shutil.rmtree(d_tmp, ignore_errors=True)

    print("  结论：同一条「一年前的项目名」，在指数曲线下几乎排到最后，")
    print("  在幂律曲线下还能进前三。没有哪条曲线「更对」，")
    print("  只有「更适合这个场景」。所以它必须是配置项。")


if __name__ == "__main__":
    main()
