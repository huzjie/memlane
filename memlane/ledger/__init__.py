"""ledger 层 —— append-only JSONL 文件账本。

为什么 SQLite 里已经有 ``receipts`` 表，还要在文件系统上再写一份：

两个表的分工不同。

- ``receipts`` 表服务于**运行时**：查幂等键、算 seq、给 CLI 看最近几条。
  它是可重建的（从 JSONL 重放）
- JSONL 文件服务于**审计与恢复**：它是不可重建的。SQLite 文件损坏、
  进程 A 写库时被杀、需要证明"这条记录确实在某个时刻被写入过"——
  这些场景都只能靠文件

再具体一点，JSONL 有四个 SQLite 给不了的性质：

1. 追加写原子性：小于 ``PIPE_BUF``（4096 字节）的 write 在本地文件系统上
   是原子的，不会出现半行
2. 可以 ``tail -f`` 实时看
3. 损坏只影响一行；JSON 数组或 SQLite 页坏了可能整块不可读
4. 可以被任何语言、任何机器用 ``grep``/``jq`` 处理，不依赖本项目

第四点是关键：审计的人通常不是写这个系统的人。
"""

from __future__ import annotations

from .journal import Journal, JournalEntry
from .chain import ChainVerifier, ChainReport, anchor_digest, entry_digest
from .replay import Replayer, ReplayPlan, ReplayOutcome, cover_ratio
from .compact import CompactReport, compact_journal
from .rotate import RotateReport, rotate_if_needed

__all__ = [
    "Journal",
    "JournalEntry",
    "ChainVerifier",
    "ChainReport",
    "anchor_digest",
    "entry_digest",
    "Replayer",
    "ReplayPlan",
    "ReplayOutcome",
    "cover_ratio",
    "compact_journal",
    "CompactReport",
    "rotate_if_needed",
    "RotateReport",
]
