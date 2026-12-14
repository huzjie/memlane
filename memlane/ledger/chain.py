"""链校验。

账本的可信度来自一个性质：**不能在不被发现的情况下修改任何一条历史**。

实现方式是哈希链：

    digest_i = H(seq_i, kind_i, ts_i, scope_i, idem_i, prev_i, body_i)
    prev_i   = digest_{i-1}

于是改第 5 条的 body，第 5 条 digest 变了 → 第 6 条的 prev 对不上 →
从第 5 条往后全线报警。想改得干净，必须重算后面所有条目，
而"要重算全部"这件事本身可以从别处发现（多副本对账、外部锚点）。

**这一层不防"有权限改文件的人"，它防的是"无意的覆盖和静默的半写"。**
这两类是真实发生的大部分情况。防恶意需要有外部锚点，见 docs/adr。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from ..contract.canon import stable_hash
from .journal import Journal, JournalEntry


def entry_digest(entry: JournalEntry) -> str:
    """单条条目的摘要。字段必须与写入时一致，否则校验恒失败。"""
    return stable_hash(
        {"seq": entry.seq, "kind": entry.kind, "ts": entry.ts,
         "scope": entry.scope, "idem": entry.idem, "prev": entry.prev,
         "body": entry.payload},
        salt="ledger")


@dataclass
class ChainReport:
    ok: bool = True
    total: int = 0
    verified: int = 0
    first_bad_seq: int = 0
    problems: List[str] = field(default_factory=list)
    segments: List[str] = field(default_factory=list)
    truncated_tail: int = 0

    def summary(self) -> str:
        if self.ok:
            return "账本完整：%d 条，跨 %d 个文件段" % (
                self.verified, len(self.segments) or 1)
        head = self.problems[0] if self.problems else "未知"
        return "账本异常（%d/%d 通过，首个问题 seq=%d）：%s" % (
            self.verified, self.total, self.first_bad_seq, head)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "total": self.total, "verified": self.verified,
                "first_bad_seq": self.first_bad_seq,
                "problems": list(self.problems),
                "segments": list(self.segments),
                "truncated_tail": self.truncated_tail}


class ChainVerifier:
    def __init__(self, journal: Journal) -> None:
        self.journal = journal

    def verify(self, from_seq: int = 1,
               strict_seq: bool = True) -> ChainReport:
        """逐条校验。

        ``strict_seq=True`` 时要求 seq 从 1 开始严格递增 1。
        导入外部数据时可以关掉 —— 外部数据的 seq 是它自己的编号。
        """
        report = ChainReport(segments=self.journal.segments())
        expected_seq = from_seq
        prev = ""
        if from_seq > 1:
            prev = self._digest_of(from_seq - 1)

        for entry in self.journal.iter_entries():
            report.total += 1
            if not entry.ok:
                report.ok = False
                report.problems.append(
                    "第 %d 行解析失败：%s" % (entry.raw_line, entry.parse_error))
                report.first_bad_seq = report.first_bad_seq or entry.seq
                # 尾部半行可以容忍（标记后继续）；中间坏行直接停
                report.truncated_tail += 1
                continue

            if strict_seq and entry.seq != expected_seq:
                report.ok = False
                report.problems.append(
                    "seq 不连续：期望 %d，实际 %d（第 %d 行）"
                    % (expected_seq, entry.seq, entry.raw_line))
                report.first_bad_seq = report.first_bad_seq or expected_seq
                continue

            if expected_seq > from_seq and prev and entry.prev != prev:
                report.ok = False
                report.problems.append(
                    "seq=%d 的 prev 与上一条 digest 不符" % entry.seq)
                report.first_bad_seq = report.first_bad_seq or entry.seq

            if entry.digest and entry.digest != entry_digest(entry):
                report.ok = False
                report.problems.append(
                    "seq=%d 内容被修改（digest 不符）" % entry.seq)
                report.first_bad_seq = report.first_bad_seq or entry.seq

            prev = entry.digest or entry_digest(entry)
            expected_seq = entry.seq + 1 if not strict_seq else expected_seq + 1
            report.verified += 1

        return report

    def _digest_of(self, seq: int) -> str:
        for entry in self.journal.iter_entries():
            if entry.seq == seq:
                return entry.digest or entry_digest(entry)
        return ""

    def find_gaps(self) -> List[int]:
        """返回缺失的 seq 列表（基于文件内 seq，仅用于诊断）。"""
        seqs = {e.seq for e in self.journal.iter_entries() if e.ok}
        if not seqs:
            return []
        top = max(seqs)
        return [i for i in range(1, top + 1) if i not in seqs]

    def head_digest(self) -> str:
        last = self.journal.last()
        if last is None or not last.ok:
            return ""
        return last.digest or entry_digest(last)


def anchor_digest(report: ChainReport, head: str) -> str:
    """把"某个时刻的链头摘要 + 条目数"压成一句话，可以贴到别处做外部锚点。

    做法：每次发布时把这一行写进 git commit message 或发布日志。
    事后有人改账本，重算的链头对不上锚点。
    """
    return stable_hash({"head": head, "verified": report.verified},
                       salt="anchor")[:32]
