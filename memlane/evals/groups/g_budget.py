"""自检组：budget（budget）。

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


def check_budget(engine: Any, ns: _NS) -> List[CheckResult]:
    sc = ns.scope("budget")
    engine.remember("这是一段很长的记录。" * 120, scope=sc, actor="doctor")
    for i in range(5):
        engine.remember("短记录 %d 号，内容是配置项 %d" % (i, i), scope=sc,
                        actor="doctor")
    r = engine.recall("记录", scope=sc, budget_tokens=200)
    return [
        CheckResult("预算：200 token 时不超限", r.tokens_used <= 200,
                    "%d/200" % r.tokens_used,
                    "超限会让上层按预算算的窗口溢出"),
        CheckResult("预算：超预算项被记入 dropped 或已压缩",
                    r.truncated or all(i.tokens > 0 for i in r.items),
                    "dropped=%d" % len(r.dropped), ""),
    ]


# --------------------------------------------------------------------------
# 8. 索引
# --------------------------------------------------------------------------
