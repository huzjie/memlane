"""自检组：scope_isolated（isolation）。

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


def check_scope_isolated(engine: Any, ns: _NS) -> List[CheckResult]:
    from ...contract.claim import ClaimKey
    from ...contract.scope import Scope
    a = Scope("__doctor__", "alice_" + ns.stamp, "iso")
    b = Scope("__doctor__", "bob_" + ns.stamp, "iso")
    engine.remember("密钥交接给 alice: hunter2", scope=a, actor="doctor")
    rb = engine.recall("密钥 alice 交接", scope=b, budget_tokens=600)
    texts = " ".join(i.text for i in rb.items)
    out = [CheckResult(
        "隔离：跨 subject 召回不到对方记忆", "hunter2" not in texts,
        "命中 %d 条" % rb.count, "这是最严重的漏洞，必须为 PASS")]

    ra = engine.recall("密钥 alice 交接", scope=a, budget_tokens=600)
    out.append(CheckResult(
        "隔离：本作用域内能召回自己写入的", ra.count >= 1,
        "%d 条" % ra.count, ""))

    engine.set_claim("sec.token", "hunter2", a, actor="doctor")
    cb = engine.claims.current(ClaimKey(b, "sec.token"))
    out.append(CheckResult(
        "隔离：claim 不跨作用域泄漏", cb is None,
        "bob 侧 %r" % (cb.value if cb else None), ""))
    return out


# --------------------------------------------------------------------------
# 7. 预算
# --------------------------------------------------------------------------
