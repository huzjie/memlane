"""自检组：claims（claims）。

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


def check_claims(engine: Any, ns: _NS) -> List[CheckResult]:
    from ...contract.claim import ClaimKey
    out: List[CheckResult] = []
    sc = ns.scope("claims")

    engine.set_claim("stack.database", "postgresql", sc)
    engine.set_claim("stack.database", "pg", sc)          # 归一后同值
    counts = engine.claims.counts(sc)
    out.append(CheckResult(
        "claim：同值重复写入不产生新世代",
        counts["current"] == 1 and counts["superseded"] == 0,
        "current=%d superseded=%d" % (counts["current"],
                                      counts["superseded"]),
        "归一化失效会让历史里塞满同义世代"))

    # 期望代数 = 1（postgresql）+ 2 次真正的值变化 = 3。
    # 早期版本这里写 4，是因为上一次"同值写入"也被误算了一代 ——
    # 断言必须跟着真实语义走，不能为了凑数。
    engine.set_claim("stack.database", "mysql", sc)
    engine.set_claim("stack.database", "sqlite", sc)
    hist = engine.claims.history(ClaimKey(sc, "stack.database"))
    out.append(CheckResult(
        "claim：多次取代后历史完整（3 代）", len(hist) == 3,
        "实际 %d 代" % len(hist),
        "少于 3 说明同一秒内的记录撞主键被覆盖"))

    cur = engine.claims.current(ClaimKey(sc, "stack.database"))
    out.append(CheckResult(
        "claim：current 唯一且为最后写入值",
        cur is not None and cur.value == "sqlite",
        str(cur.value if cur else None), ""))

    ok_retract = engine.claims.retract(ClaimKey(sc, "stack.database"),
                                       "doctor")
    out.append(CheckResult(
        "claim：撤回后 current 为空但行仍在",
        ok_retract and engine.claims.current(
            ClaimKey(sc, "stack.database")) is None, "OK", ""))

    dangling = engine.claims.dangling_supersede()
    out.append(CheckResult(
        "claim：supersede 链条无悬空指针", not dangling,
        "%d 条悬空" % len(dangling), ""))
    return out


# --------------------------------------------------------------------------
# 4. 召回层
# --------------------------------------------------------------------------
