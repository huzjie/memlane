"""Atom —— 原始记录（append-only）。

为什么原始层必须存在，而且要 append-only：

提炼（extract）一定会有损。SeaMem 那篇论文的结论很直接：被测的记忆系统
在 MemoryAgentBench 上全部低于"模型直接读完整历史"。原因不是提炼得不好，
而是**提炼时就决定了什么重要，而重要的判断标准在三个月后可能已经变了**。

所以分两层：

- ``atom``    原文 + 来源 + 时间。只追加，永不修改。是追责的唯一凭据
- ``claim``   从 atom 提炼出的结构化事实。可以被取代、被淘汰

丢掉 atom 的后果非常具体：三个月后有人问"当时是谁说要改配置的"，
你只有一条 ``deploy.window=friday``，不知道是谁、什么场景、原话怎么说的。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .canon import stable_hash
from .errors import ContractError
from .scope import Scope

_KINDS = ("message", "tool_result", "document", "decision", "observation", "note")


class AtomKind:
    MESSAGE = "message"
    TOOL_RESULT = "tool_result"
    DOCUMENT = "document"
    DECISION = "decision"
    OBSERVATION = "observation"
    NOTE = "note"
    ALL = _KINDS


class AtomStatus:
    ACTIVE = "active"
    TOMBSTONED = "tombstoned"   # 内容已清空但保留骨架（被遗忘权）


@dataclass(frozen=True)
class SourceRef:
    """来源。用于回溯"这条记忆从哪来"。

    ``trace`` 是外部世界的定位符：会话 id + 消息序号、文件路径 + 行号、
    URL + 抓取时间。它必须在原始系统里**可再次定位**，否则等于没有。
    """

    kind: str = "conversation"
    ref: str = ""
    trace: str = ""

    def __post_init__(self) -> None:
        if not self.kind:
            raise ContractError("SourceRef.kind 不能为空",
                               hint="常用值：conversation / file / url / tool")
        object.__setattr__(self, "kind", str(self.kind))
        object.__setattr__(self, "ref", str(self.ref))
        object.__setattr__(self, "trace", str(self.trace))

    def to_dict(self) -> Dict[str, str]:
        return {"kind": self.kind, "ref": self.ref, "trace": self.trace}

    @classmethod
    def from_dict(cls, data: Any) -> "SourceRef":
        if isinstance(data, SourceRef):
            return data
        if isinstance(data, str):
            return cls("conversation", data, "")
        if not isinstance(data, dict):
            raise ContractError(
                "SourceRef 必须是 dict 或字符串",
                hint="{'kind':'file','ref':'src/app.py','trace':'L120'}")
        return cls(str(data.get("kind", "conversation")),
                   str(data.get("ref", "")),
                   str(data.get("trace", "")))


@dataclass
class Atom:
    """一条不可变的原始记录。"""

    id: str
    scope: Scope
    kind: str
    text: str
    created_at: str
    source: SourceRef = field(default_factory=SourceRef)
    role: str = "user"
    status: str = AtomStatus.ACTIVE
    tokens: int = 0
    digest: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope):
            raise ContractError("Atom.scope 必须是 Scope",
                               hint="用 Scope.parse('acme/alice') 构造")
        if self.kind not in _KINDS:
            raise ContractError(
                "Atom.kind 必须是 %s 之一，收到 %r"
                % ("/".join(_KINDS), self.kind),
                hint="会话消息用 message；工具返回用 tool_result")
        if not isinstance(self.text, str):
            raise ContractError(
                "Atom.text 必须是字符串，收到 %r" % (type(self.text).__name__,),
                hint="结构化数据先序列化，别直接塞 dict")
        if self.tokens < 0:
            raise ContractError("Atom.tokens 不能为负")
        if not self.digest:
            # digest 必须包含 created_at。
            #
            # 只用 scope+kind+text 算的话，「同一句话在不同的时间说了两次」
            # 会得到同一个 id → 第二次写被 ``INSERT OR IGNORE`` 静默丢弃。
            # 表面现象是"用户重复强调的事，记忆里只有一条"，
            # 而时间信息也一起丢了（剩下的是哪个时间点，取决于写入顺序）。
            # 时间本来就属于这条记录的内容，理应进指纹。
            self.digest = stable_hash(
                [self.scope.to_dict(), self.kind, self.text, self.created_at],
                salt="atom")
        if not self.id:
            self.id = "at_" + self.digest[:20]

    @property
    def is_tombstoned(self) -> bool:
        return self.status == AtomStatus.TOMBSTONED

    def tombstone(self) -> "Atom":
        """清空文本但保留骨架。

        **不删行**。删行之后 claim 的 ``evidence`` 指向一个不存在的 id，
        检索到 claim 想回溯会拿到空 —— 而那正是审计要用的时刻。

        注意：tombstone 后 text 变空，但 ``digest`` **保持原值**。
        因为 digest 是"内容曾经是什么"的指纹，改了它就没法证明
        "这条是被清空的、没有被替换成别的内容"。
        """
        return Atom(
            id=self.id, scope=self.scope, kind=self.kind, text="",
            created_at=self.created_at, source=self.source, role=self.role,
            status=AtomStatus.TOMBSTONED, tokens=0, digest=self.digest,
            meta=dict(self.meta, tombstoned_at=self.meta.get("tombstoned_at")),
        )

    def approx_tokens(self, chars_per_token: float = 1.6) -> int:
        """粗估 token。

        ``chars_per_token=1.6`` 是对中文偏保守的估计（英文约 4）。
        精算需要 tokenizer，而 tokenizer 是模型相关的 —— 记忆层不该
        绑死某个模型，所以宁可高估：高估的后果是多召回一点，
        低估的后果是拼上下文时超预算被截断。
        """
        if self.tokens:
            return self.tokens
        return max(1, int(len(self.text) / chars_per_token) + 1)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "scope": self.scope.to_dict(),
            "kind": self.kind,
            "text": self.text,
            "created_at": self.created_at,
            "source": self.source.to_dict(),
            "role": self.role,
            "status": self.status,
            "tokens": self.tokens,
            "digest": self.digest,
            "meta": dict(self.meta),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Atom":
        return cls(
            id=str(data.get("id", "")),
            scope=Scope.from_dict(data.get("scope")),
            kind=str(data.get("kind", "message")),
            text=str(data.get("text", "")),
            created_at=str(data.get("created_at", "")),
            source=SourceRef.from_dict(data.get("source") or {}),
            role=str(data.get("role", "user")),
            status=str(data.get("status", AtomStatus.ACTIVE)),
            tokens=int(data.get("tokens", 0)),
            digest=str(data.get("digest", "")),
            meta=dict(data.get("meta") or {}),
        )


def make_atom(scope: Scope, text: str, created_at: str,
              kind: str = AtomKind.MESSAGE, role: str = "user",
              source: Optional[SourceRef] = None,
              meta: Optional[Dict[str, Any]] = None) -> Atom:
    """便捷构造器。id 与 digest 由内容推导，同内容同 scope 得同 id。"""
    return Atom(id="", scope=scope, kind=kind, text=text,
                created_at=created_at, source=source or SourceRef(),
                role=role, meta=meta or {})


def unique_atoms(atoms: List[Atom]) -> List[Atom]:
    """按 id 去重，保留第一次出现的顺序。

    去重必须用 id（由 scope+kind+text 推导），不能用文本：不同作用域下
    同一句话是两条独立记录，用文本去重会把别人的话说没。
    """
    seen: set = set()
    out: List[Atom] = []
    for a in atoms:
        if a.id in seen:
            continue
        seen.add(a.id)
        out.append(a)
    return out
