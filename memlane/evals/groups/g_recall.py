"""自检组：recall（recall）。

由 ``memlane.evals.checks.run_doctor`` 依次调用。单独成文件是为了让
每个组能独立定位失败原因 —— 455 行挤在一个文件里时，出了问题要翻很久
才知道是哪一组。

改这里的检查时注意：每条 check 用 ``__doctor__`` 作 tenant，
且每次运行带唯一后缀。检查必须幂等，否则第二遍 doctor 会读到第一遍
留下的数据 —— 自检本身不幂等，是最容易骗过自己的一类 bug。
"""


from __future__ import annotations

from typing import Any

from ..checks import CheckResult
from ..checks import _NS


def check_recall(engine: Any, ns: _NS) -> List[CheckResult]:
    out: List[CheckResult] = []
    sc = ns.scope("recall")
    engine.remember("部署只在周四，不要周一动生产。", scope=sc, actor="doctor")
    engine.remember("数据库用 PostgreSQL，迁移到 PG 的事下周再说。", scope=sc,
                    actor="doctor")
    engine.remember("回复尽量简洁，不要长篇大论。", scope=sc, actor="doctor")

    r = engine.recall("部署 周四", scope=sc, budget_tokens=600)
    out.append(CheckResult(
        "召回：按词法能找到目标记忆", r.count >= 1, "命中 %d 条" % r.count, ""))

    texts = " ".join(i.text for i in r.items)
    out.append(CheckResult(
        "召回：结果里包含 '周四' 相关原文", "周四" in texts,
        texts[:40].replace("\n", " "), ""))

    out.append(CheckResult(
        "召回：每条都带 why 解释", all(i.why for i in r.items),
        "OK", "没有解释用户无法判断该不该信"))

    out.append(CheckResult(
        "召回：token 消耗不超预算", r.tokens_used <= r.budget_tokens,
        "%d/%d" % (r.tokens_used, r.budget_tokens), ""))

    tiny = engine.recall("部署 周四", scope=sc, budget_tokens=120)
    out.append(CheckResult(
        "召回：极小预算下仍给出内容（降级生效）", tiny.count >= 1,
        "预算 120 → %d 条" % tiny.count,
        "为 0 说明降级没实现，一次裁断"))

    empty = engine.recall("", scope=sc, budget_tokens=600)
    out.append(CheckResult(
        "召回：空查询退化为最近记录", empty.count >= 1, "%d 条" % empty.count,
        ""))

    # 全新的无关话题必须返回空，而不是硬凑最近记录
    miss = engine.recall("量子色动力学胶子禁闭", scope=sc, budget_tokens=600)
    out.append(CheckResult(
        "召回：完全无关的话题返回空而非硬凑",
        miss.count == 0 and not miss.claims,
        "%d 条" % miss.count,
        "硬凑会让模型拿无关记忆当上下文开始胡说"))
    return out


# --------------------------------------------------------------------------
# 5. 账本
# --------------------------------------------------------------------------
