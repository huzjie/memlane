"""自检组：ledger（ledger）。

由 ``memlane.evals.checks.run_doctor`` 依次调用。单独成文件是为了让
每个组能独立定位失败原因 —— 455 行挤在一个文件里时，出了问题要翻很久
才知道是哪一组。

改这里的检查时注意：每条 check 用 ``__doctor__`` 作 tenant，
且每次运行带唯一后缀。检查必须幂等，否则第二遍 doctor 会读到第一遍
留下的数据 —— 自检本身不幂等，是最容易骗过自己的一类 bug。
"""


from __future__ import annotations

import os
import tempfile
from typing import Any

from ..checks import CheckResult
from ..checks import _NS


def check_ledger(engine: Any, ns: _NS) -> List[CheckResult]:
    from ...contract.timeutil import iso_now
    from ...ledger.chain import ChainVerifier, entry_digest
    from ...ledger.journal import Journal, JournalEntry
    out: List[CheckResult] = []

    report = ChainVerifier(engine.journal).verify(strict_seq=False)
    out.append(CheckResult(
        "账本：哈希链完整", report.ok, report.summary(),
        "详见 'memlane ledger verify'"))

    sc = ns.scope("ledger")
    before = engine.receipts.head()
    o1 = engine.remember("账本自检 A", scope=sc, actor="doctor")
    o2 = engine.remember("账本自检 A", scope=sc, actor="doctor")
    out.append(CheckResult(
        "账本：相同请求第二次命中幂等键",
        o1.seq == o2.seq and o2.replay,
        "seq %d / %d replay=%s" % (o1.seq, o2.seq, o2.replay),
        "重放不幂等会导致记忆重复占预算"))

    out.append(CheckResult(
        "账本：seq 单调递增", engine.receipts.head() > before,
        "%d → %d" % (before, engine.receipts.head()), ""))

    gaps = engine.receipts.gaps()
    out.append(CheckResult("账本：回执无缺号", not gaps,
                           "缺 %d 段" % len(gaps), ""))

    tmp = os.path.join(tempfile.mkdtemp(), "j.jsonl")
    j = Journal(tmp)
    e1 = JournalEntry(seq=1, kind="append", ts=iso_now(), scope="x",
                      payload={}, prev="")
    e1.digest = entry_digest(e1)
    j.append(e1)
    e3 = JournalEntry(seq=3, kind="append", ts=iso_now(), scope="x",
                      payload={}, prev=e1.digest)
    e3.digest = entry_digest(e3)
    j.append(e3)
    caught = not ChainVerifier(j).verify(strict_seq=True).ok
    out.append(CheckResult(
        "账本：跳号能被检出（不静默续写）", caught,
        "OK" if caught else "未检出",
        "跳号必须停机，续写会让空洞被永久掩盖"))
    return out


# --------------------------------------------------------------------------
# 6. 作用域隔离
# --------------------------------------------------------------------------
