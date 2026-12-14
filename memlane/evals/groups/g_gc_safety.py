"""自检组：gc_safety（gc_safety）。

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


def check_gc_safety(engine: Any, ns: _NS) -> List[CheckResult]:
    sc = ns.scope("gc")
    engine.set_claim("gc.anchor", "keep-me", sc, actor="doctor")
    before = engine.atoms.count(sc)
    report = engine.gc.run(sc, dry_run=True)
    after = engine.atoms.count(sc)
    return [
        CheckResult("GC：默认预演不删除任何数据", before == after,
                    "%d → %d" % (before, after),
                    "该留删了是最恶劣的失败方式"),
        CheckResult("GC：dry_run 标记正确", report.dry_run, "", ""),
    ]
