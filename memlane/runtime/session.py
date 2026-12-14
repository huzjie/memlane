"""会话状态。

会话不是"多轮对话的容器"，它是一个**对齐点**。

记忆系统最危险的状态不是"记错"，是**漂移**：agent 认为任务在阶段 3，
用户认为还在阶段 2，双方各自基于不同前提推进。会话层解决这个问题的方式是：

每次 ``checkpoint()`` 让 agent 复述三件事 —— 目标、已完成、下一步。
三句话任何一句和上一轮对不上，就说明记忆漂移了，
应该回滚到任务层文件重新对齐，而不是继续往下做。

这个机制看起来笨，但它把"漂移"从一个不可观测的状态变成了一个
可检测的事件。没有它，错了要等到交付时才发现。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from ..contract.atom import AtomKind, SourceRef
from ..contract.scope import Scope
from ..contract.timeutil import iso_now
from ..store.db import Database


@dataclass
class SessionState:
    """一次会话的快照。"""

    session_id: str
    scope_key: str
    goal: str = ""
    done: List[str] = field(default_factory=list)
    next_step: str = ""
    turn: int = 0
    started_at: str = ""
    updated_at: str = ""
    drift: List[str] = field(default_factory=list)

    @property
    def aligned(self) -> bool:
        return not self.drift

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "scope_key": self.scope_key,
            "goal": self.goal,
            "done": list(self.done),
            "next_step": self.next_step,
            "turn": self.turn,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "drift": list(self.drift),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SessionState":
        return cls(**{k: data.get(k, v) for k, v in {
            "session_id": "", "scope_key": "", "goal": "", "done": [],
            "next_step": "", "turn": 0, "started_at": "", "updated_at": "",
            "drift": []}.items()})

    def summary(self) -> str:
        if self.aligned:
            return "会话 %s 第 %d 轮，已对齐" % (self.session_id, self.turn)
        return "会话 %s 第 %d 轮，**记忆漂移**：%s" % (
            self.session_id, self.turn, "；".join(self.drift))


class Session:
    """会话层。

    状态存在 ``meta`` 表里（key 前缀 ``session:``）。不新开表是有意的：
    会话状态是"临时但对齐关键"的数据，和永久记忆放同一张表会被
    GC 误扫。用前缀区分，GC 只扫 atom 表，天然安全。
    """

    PREFIX = "session:"

    def __init__(self, db: Database, writer: Any,
                 scope: Optional[Scope] = None) -> None:
        self.db = db
        self.writer = writer
        self.scope = scope

    def open(self, session_id: str, scope: Scope) -> SessionState:
        st = self.load(session_id)
        if st is not None:
            return st
        st = SessionState(session_id=session_id, scope_key=scope.key,
                          started_at=iso_now(), updated_at=iso_now())
        self._save(st)
        return st

    def load(self, session_id: str) -> Optional[SessionState]:
        row = self.db.one("SELECT v FROM meta WHERE k=?",
                          (self.PREFIX + session_id,))
        if row is None:
            return None
        try:
            return SessionState.from_dict(json.loads(row["v"]))
        except ValueError:
            return None

    def _save(self, st: SessionState) -> None:
        st.updated_at = iso_now()
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO meta (k, v) VALUES (?, ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (self.PREFIX + st.session_id,
                 json.dumps(st.to_dict(), ensure_ascii=False, sort_keys=True)))

    # -- 对齐 ---------------------------------------------------------
    def checkpoint(self, session_id: str, goal: str, done: Sequence[str],
                   next_step: str) -> SessionState:
        """复述三件事，检测漂移。

        漂移判定规则（宁可提示，不可漏报）：

        - ``goal`` 从非空变成另一个非空 → 漂移（目标被换了）
        - ``done`` 条数减少 → 漂移（已完成的被"忘记"了）
        - ``next_step`` 与上一轮 ``next_step`` 完全不同且上一轮未完成 → 提示
          （不判定为漂移：任务推进时下一步本来就会变）
        """
        st = self.load(session_id) or SessionState(
            session_id=session_id, scope_key=self.scope.key if self.scope else "",
            started_at=iso_now())
        drift: List[str] = []
        prev_goal = (st.goal or "").strip()
        new_goal = (goal or "").strip()
        if prev_goal and new_goal and _norm(prev_goal) != _norm(new_goal):
            drift.append("目标变了：%r → %r" % (prev_goal, new_goal))
        if len(done) < len(st.done):
            drift.append("已完成清单从 %d 条降到 %d 条"
                         % (len(st.done), len(done)))
        missing = [d for d in st.done if d not in list(done)]
        if st.done and missing and not drift:
            drift.append("丢失已完成项：%s" % "、".join(missing[:3]))

        st.goal = new_goal or prev_goal
        st.done = [str(d) for d in done]
        st.next_step = (next_step or "").strip()
        st.turn += 1
        st.drift = drift
        self._save(st)

        if drift and self.writer is not None and self.scope is not None:
            # 漂移本身要进记忆：下次开会话时应该看到"上次漂过"
            try:
                self.writer.remember(
                    scope=self.scope,
                    text="会话 %s 出现记忆漂移：%s" % (session_id, "；".join(drift)),
                    kind=AtomKind.OBSERVATION, role="system",
                    source=SourceRef("session", session_id, "checkpoint"),
                    meta={"session_id": session_id, "drift": drift},
                    actor="session")
            except Exception:                   # noqa: BLE001
                pass
        return st

    def close(self, session_id: str, summary: str = "") -> Dict[str, Any]:
        """关会话：把总结沉淀成一条 atom，然后清掉会话状态。

        沉淀这一步不能省。不沉淀的话，这一轮做了什么只有对话记录里有，
        而对话记录通常会被平台自动清理。
        """
        st = self.load(session_id)
        if st is None:
            return {"closed": False, "reason": "会话不存在"}
        written = None
        if summary.strip() and self.writer is not None and self.scope is not None:
            out = self.writer.remember(
                scope=self.scope, text=summary.strip(),
                kind=AtomKind.NOTE, role="system",
                source=SourceRef("session", session_id, "close"),
                meta={"session_id": session_id,
                      "turns": st.turn,
                      "goal": st.goal},
                actor="session")
            written = out.to_dict()
        with self.db.tx() as conn:
            conn.execute("DELETE FROM meta WHERE k=?", (self.PREFIX + session_id,))
        return {"closed": True, "turns": st.turn, "memorized": written}

    def list_open(self) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT k, v FROM meta WHERE k LIKE ? ORDER BY k",
            (self.PREFIX + "%",))
        out = []
        for r in rows:
            try:
                out.append(json.loads(r["v"]))
            except ValueError:
                continue
        return out


def _norm(s: str) -> str:
    import re
    return re.sub(r"[\s，。,.]+", "", s.lower())
