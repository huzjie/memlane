"""滚动与压缩。

两件不同的事，分开做：

**滚动**（rotate）：当前段超过阈值就开新段。旧段只读不删。
目的只是让单文件别涨到几百 MB —— 大文件读取、tail、grep 都变慢。

**压缩**（compact）：把若干旧段合并成一个"快照段 + 已应用标记"。
注意它不是"删掉历史"：

- 快照段保留**最终状态**（每个 atom 的最后形态、每个 claim 的最后一代）
- 被合并的段移到 ``archive/`` 目录，**不删**
- 生成的快照段带 ``kind="snapshot"`` 与源段清单，可追溯

为什么不做"真删"：删了之后链断了，verify 会永久报警，用户就会
学会忽略报警 —— 又是"误报毁掉全部警告"那条规律。
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..contract.canon import canonical_json, stable_hash
from ..contract.atom import Atom
from ..contract.timeutil import iso_now
from .chain import entry_digest
from .journal import Journal, JournalEntry


@dataclass
class RotateReport:
    rotated: bool = False
    old_path: str = ""
    new_path: str = ""
    size: int = 0

    def summary(self) -> str:
        if not self.rotated:
            return "未触发滚动（当前段 %d 字节）" % self.size
        return "已滚动：%s → %s" % (
            os.path.basename(self.old_path), os.path.basename(self.new_path))


def rotate_if_needed(journal: Journal, max_bytes: int = 8 * 1024 * 1024
                     ) -> RotateReport:
    """超过阈值则把当前段改名并把 journal 指向新段。

    改名而不是复制：改名的原子性由文件系统保证，复制到一半被杀会留下
    两个都不完整的文件。
    """
    size = journal.size()
    if size < max_bytes:
        return RotateReport(rotated=False, old_path=journal.path,
                            new_path=journal.path, size=size)
    old = journal.path
    stem = old[:-6] if old.endswith(".jsonl") else old
    n = 1
    while os.path.exists("%s-%06d.jsonl" % (stem, n)):
        n += 1
    rotated = "%s-%06d.jsonl" % (stem, n)
    os.rename(old, rotated)
    # 新段的 seq 必须接上旧段。从旧段最后一条读出来。
    tail = Journal(rotated).last()
    start = (tail.seq if tail else 0)
    with open(old, "w", encoding="utf-8", newline="\n") as f:
        f.write("# memlane journal segment begins after seq=%d\n" % start)
        f.flush()
        os.fsync(f.fileno())
    return RotateReport(rotated=True, old_path=rotated, new_path=old, size=size)


@dataclass
class CompactReport:
    segments: int = 0
    sources: List[str] = field(default_factory=list)
    atoms_kept: int = 0
    claims_kept: int = 0
    snapshot: str = ""
    archive_dir: str = ""

    def summary(self) -> str:
        if self.segments == 0:
            return "无需压缩（少于 2 个段）"
        return ("已压缩 %d 个段 → %s（保留 %d 条 atom、%d 条 claim 的最终状态，"
                "原段归档到 %s）"
                % (self.segments, os.path.basename(self.snapshot),
                   self.atoms_kept, self.claims_kept, self.archive_dir))


def compact_journal(folder: str, keep_recent: int = 2,
                    dry_run: bool = True) -> CompactReport:
    """把除最近 ``keep_recent`` 个之外的所有段压成一个快照段。"""
    if not os.path.isdir(folder):
        return CompactReport()
    names = sorted(n for n in os.listdir(folder)
                   if n.startswith("journal") and n.endswith(".jsonl"))
    if len(names) <= keep_recent:
        return CompactReport()

    sources = names[:len(names) - keep_recent]
    atoms: Dict[str, Dict[str, Any]] = {}
    claims: Dict[str, Dict[str, Any]] = {}
    last_seq = 0
    last_digest = ""

    for name in sources:
        j = Journal(os.path.join(folder, name))
        for entry in j.iter_entries():
            if not entry.ok:
                continue
            last_seq = max(last_seq, entry.seq)
            last_digest = entry.digest or entry_digest(entry)
            for raw in entry.payload.get("atoms") or []:
                try:
                    a = Atom.from_dict(raw)
                except Exception:               # noqa: BLE001
                    continue
                atoms[a.id] = a.to_dict()
            for raw in entry.payload.get("claims") or []:
                cid = str(raw.get("key", "")) + "|" + canonical_json(
                    raw.get("scope"))
                claims[cid] = raw     # 后来的覆盖前面的（保持最终状态）

    report = CompactReport(segments=len(sources), sources=sources,
                           atoms_kept=len(atoms), claims_kept=len(claims))
    if dry_run:
        return report

    snapshot = "snapshot-%s.jsonl" % iso_now().replace(":", "").replace("-", "")
    snap_path = os.path.join(folder, snapshot)
    entry = JournalEntry(
        seq=last_seq, kind="snapshot", ts=iso_now(), scope="*",
        payload={"atoms": list(atoms.values()),
                 "claims": list(claims.values()),
                 "sources": sources},
        digest="")
    entry.digest = stable_hash(
        {"seq": entry.seq, "kind": entry.kind, "ts": entry.ts,
         "body": entry.payload}, salt="snapshot")
    Journal(snap_path).append(entry)

    archive = os.path.join(folder, "archive")
    os.makedirs(archive, exist_ok=True)
    for name in sources:
        shutil.move(os.path.join(folder, name), os.path.join(archive, name))

    report.snapshot = snap_path
    report.archive_dir = archive
    return report
