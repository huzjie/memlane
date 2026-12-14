"""自检组：idempotency（idempotency）。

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


def check_idempotency(engine: Any, ns: _NS) -> List[CheckResult]:
    sc = ns.scope("idem")
    key = "doctor-idem-" + ns.stamp
    o1 = engine.remember("幂等自检文本", scope=sc, actor="doctor",
                         idempotency_key=key)
    o2 = engine.remember("幂等自检文本", scope=sc, actor="doctor",
                         idempotency_key=key)
    n = engine.atoms.count(sc)
    return [
        CheckResult("幂等：同键两次写入只落一条",
                    o1.seq == o2.seq and n == 1,
                    "atoms=%d seq=%d/%d" % (n, o1.seq, o2.seq), ""),
        CheckResult("幂等：第二次标记为 replay", o2.replay,
                    str(o2.replay), ""),
    ]


# --------------------------------------------------------------------------
# 10. GC 安全
# --------------------------------------------------------------------------
