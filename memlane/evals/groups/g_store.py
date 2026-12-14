"""自检组：store（store）。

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


def check_store(engine: Any, ns: _NS) -> List[CheckResult]:
    from ...contract.atom import make_atom
    from ...contract.timeutil import iso_now
    out: List[CheckResult] = []
    sc = ns.scope("store")
    atom = make_atom(sc, "存储层自检：部署只在周四", iso_now())
    engine.atoms.insert(atom)
    got = engine.atoms.get(atom.id)
    out.append(CheckResult(
        "存储：atom 写入后可按 id 读回",
        got is not None and got.text == atom.text, atom.id[:12], ""))

    out.append(CheckResult(
        "存储：重复插入同一 atom 幂等", engine.atoms.insert(atom) is False,
        "第二次返回应为 False", ""))

    engine.atoms.tombstone(atom.id, "doctor 自检", "doctor")
    after = engine.atoms.get(atom.id)
    out.append(CheckResult(
        "存储：遗忘后骨架仍在且 digest 不变",
        after is not None and after.text == "" and after.digest == atom.digest,
        "status=%s" % (after.status if after else "?"),
        "digest 变说明连指纹都被改了，无法证明'内容曾经是它'"))
    return out


# --------------------------------------------------------------------------
# 3. claim 层
# --------------------------------------------------------------------------
