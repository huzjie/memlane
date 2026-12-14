"""JSONL 日志文件读写。

四个实现细节，每一个都对应过一类真实事故：

1. **每次写入后 fsync**。不做的话，机器掉电会丢掉最后几 KB —— 而丢掉的
   恰恰是"刚才那次写入"的证据。代价是每次写多 1-3 ms，对"每轮对话写一次"
   的频率完全不心疼。

2. **单行单次 write**。分两次写（先写 json 再写换行）时，两次之间被杀
   就留下半行。下次读到时 ``json.loads`` 抛异常，整行作废。

3. **尾部半行容错**。读取时最后一行解析失败，视为"写入被中断"，
   跳过并在报告里标出，而不是让整个文件不可读。

4. **文件内自带 seq**。不复用数据库的 seq：文件要能独立被验证，
   脱离 SQLite 之后仍然知道"第 3 条和第 4 条之间有没有缺"。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple


@dataclass
class JournalEntry:
    seq: int
    kind: str
    ts: str
    scope: str = ""
    idem: str = ""
    prev: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    digest: str = ""
    raw_line: int = 0
    parse_error: str = ""

    @property
    def ok(self) -> bool:
        return not self.parse_error

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq,
            "kind": self.kind,
            "ts": self.ts,
            "scope": self.scope,
            "idem": self.idem,
            "prev": self.prev,
            "body": self.payload,
            "d": self.digest,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], line: int = 0) -> "JournalEntry":
        return cls(
            seq=int(data.get("seq", 0)),
            kind=str(data.get("kind", "")),
            ts=str(data.get("ts", "")),
            scope=str(data.get("scope", "")),
            idem=str(data.get("idem", "")),
            prev=str(data.get("prev", "")),
            payload=dict(data.get("body") or {}),
            digest=str(data.get("d", "")),
            raw_line=line,
        )


class Journal:
    """一个 append-only 的 JSONL 文件。

    文件按大小滚动：``journal-000001.jsonl``。滚动时**不删旧文件**，
    旧文件必须一直留着，否则审计链在滚动点断掉。
    """

    def __init__(self, path: str) -> None:
        self.path = os.path.abspath(path)
        parent = os.path.dirname(self.path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)

    # -- 写 -----------------------------------------------------------
    def append(self, entry: JournalEntry) -> int:
        """追加一行，返回文件内偏移（可用于后续定位）。

        单次 ``write`` + ``flush`` + ``fsync``。
        ``newline="\n"`` 很重要：Windows 默认把 ``\n`` 翻成 ``\r\n``，
        行尾多一个 ``\r`` 会让 json 解析失败（在 Linux 上读时）。
        """
        line = json.dumps(entry.to_dict(), ensure_ascii=False,
                          sort_keys=True, separators=(",", ":")) + "\n"
        with open(self.path, "a", encoding="utf-8", newline="\n") as f:
            offset = f.tell()
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        return offset

    def append_many(self, entries: Iterable[JournalEntry]) -> int:
        """一次性追加多行。批量时只 fsync 一次。"""
        lines = [
            json.dumps(e.to_dict(), ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"))
            for e in entries]
        if not lines:
            return 0
        blob = "\n".join(lines) + "\n"
        with open(self.path, "a", encoding="utf-8", newline="\n") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        return len(lines)

    # -- 读 -----------------------------------------------------------
    def iter_entries(self) -> Iterator[JournalEntry]:
        """流式读，不把整个文件读进内存。

        尾部半行（缺 ``\n``）单独标记为 parse_error，不让它污染前面。
        """
        if not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8", newline="") as f:
            for i, line in enumerate(f, start=1):
                text = line.strip()
                if not text:
                    continue
                try:
                    data = json.loads(text)
                except ValueError as exc:
                    yield JournalEntry(
                        seq=0, kind="", ts="", parse_error="第 %d 行不可解析：%s"
                        % (i, exc), raw_line=i)
                    continue
                yield JournalEntry.from_dict(data, i)

    def read_all(self) -> List[JournalEntry]:
        return list(self.iter_entries())

    def last(self) -> Optional[JournalEntry]:
        entry = None
        for entry in self.iter_entries():
            pass
        return entry

    def size(self) -> int:
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def line_count(self) -> int:
        if not os.path.exists(self.path):
            return 0
        n = 0
        with open(self.path, "rb") as f:
            for _ in f:
                n += 1
        return n

    # -- 维护 ---------------------------------------------------------
    def truncate_corrupt_tail(self) -> int:
        """把尾部不完整的半行截掉，返回丢弃的字节数。

        只在确认是"写入被中断"后调用。**不能顺手截掉中间的行**，
        中间坏一行说明内容被篡改，必须走 verify 报错。
        """
        if not os.path.exists(self.path):
            return 0
        with open(self.path, "rb") as f:
            data = f.read()
        if not data or data.endswith(b"\n"):
            return 0
        idx = data.rfind(b"\n")
        keep = data[:idx + 1] if idx >= 0 else b""
        dropped = len(data) - len(keep)
        with open(self.path, "wb") as f:
            f.write(keep)
            f.flush()
            os.fsync(f.fileno())
        return dropped

    def segments(self) -> List[str]:
        """按序号找同目录下所有滚动段。"""
        folder = os.path.dirname(self.path)
        base = os.path.basename(self.path)
        stem = base[:-6] if base.endswith(".jsonl") else base
        if not os.path.isdir(folder):
            return [self.path]
        out = [os.path.join(folder, n) for n in os.listdir(folder)
               if n.startswith(stem) and n.endswith(".jsonl")]
        return sorted(out) or [self.path]


def read_jsonl(path: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """读纯 JSONL（不要求本项目的字段形状）。

    返回 (记录列表, 问题列表)。用于导入外部对话导出文件。
    """
    rows: List[Dict[str, Any]] = []
    problems: List[str] = []
    if not os.path.exists(path):
        return rows, ["文件不存在：%s" % path]
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f, start=1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            try:
                obj = json.loads(text)
            except ValueError as exc:
                problems.append("第 %d 行：%s" % (i, exc))
                continue
            if not isinstance(obj, dict):
                problems.append("第 %d 行不是对象" % i)
                continue
            rows.append(obj)
    return rows, problems
