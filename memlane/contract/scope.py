"""作用域。

记忆系统的第一个真实问题不是"怎么检索"，而是**"这条记忆属于谁"**。

三种朴素做法都会出事：

1. 只有一个全局库 —— A 用户的偏好漏到 B 用户身上，且无法追溯
2. 按 user_id 分库 —— 同一个人在不同项目之间的记忆互相污染
3. 按 agent_id 分库 —— 换个 agent 就"失忆"，用户认为系统坏了

所以作用域是**三段**的成员集合，检索时按"必须全匹配"处理：

    tenant / subject / stream

- ``tenant``  企业或客户边界，最强的隔离
- ``subject`` 人（或人+设备）
- ``stream``  项目 / 会话组 / 主题

为什么用 ``\x1f`` 拼而不是 ``:``：user id 里经常出现冒号和 @，
拼出来 ``a:b:c`` 无法反解，日志里看着对、实际跨了作用域。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict

from .errors import ContractError

_SEP = "\x1f"
_BAD = re.compile(r"[\x00-\x1f\x7f]")


def _clean(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ContractError(
            "%s 必须是字符串，收到 %r" % (field, type(value).__name__),
            hint="tenant/subject/stream 全部用短字符串，不要传 int 或 dict")
    v = value.strip()
    if not v:
        raise ContractError("%s 不能为空" % field,
                           hint="没有作用域的记忆等于全局记忆，不允许写入")
    if len(v) > 128:
        raise ContractError(
            "%s 长度 %d 超过 128" % (field, len(v)),
            hint="过长说明把说明文字塞进来了；作用域只放标识符")
    if _BAD.search(v):
        raise ContractError(
            "%s 含控制字符" % field,
            hint="控制字符会污染拼接键与日志，先剥离")
    return v


@dataclass(frozen=True)
class Scope:
    """一条记忆的归属。不可变 —— 改了就不是同一条记忆。"""

    tenant: str
    subject: str
    stream: str = "default"

    def __post_init__(self) -> None:
        object.__setattr__(self, "tenant", _clean(self.tenant, "tenant"))
        object.__setattr__(self, "subject", _clean(self.subject, "subject"))
        object.__setattr__(self, "stream", _clean(self.stream, "stream"))

    @property
    def key(self) -> str:
        """拼接键，用于索引与分桶。"""
        return _SEP.join((self.tenant, self.subject, self.stream))

    def contains(self, other: "Scope") -> bool:
        """self 是否覆盖 other（逐段严格相等）。"""
        return (self.tenant == other.tenant
                and self.subject == other.subject
                and self.stream == other.stream)

    def to_dict(self) -> Dict[str, str]:
        return {"tenant": self.tenant, "subject": self.subject,
                "stream": self.stream}

    @classmethod
    def from_dict(cls, data: Any) -> "Scope":
        if isinstance(data, Scope):
            return data
        if isinstance(data, str):
            return cls.from_key(data)
        if not isinstance(data, dict):
            raise ContractError(
                "Scope 必须是 dict 或 'a\\x1fb\\x1fc' 形式的字符串",
                hint="from_dict({'tenant':..., 'subject':...})")
        return cls(str(data.get("tenant", "")), str(data.get("subject", "")),
                   str(data.get("stream", "default")))

    @classmethod
    def from_key(cls, key: str) -> "Scope":
        parts = key.split(_SEP)
        if len(parts) != 3:
            raise ContractError(
                "作用域键段数 %d，应为 3" % len(parts),
                hint="作用域键由 tenant\\x1fsubject\\x1fstream 组成")
        return cls(parts[0], parts[1], parts[2])

    @classmethod
    def parse(cls, text: str) -> "Scope":
        """CLI 友好格式：``tenant/subject[/stream]``。

        用最后一个 ``/`` 切 stream，因为 subject 常常是 ``alice/dev``
        这样的路径（编辑器里的账号），按第一个 ``/`` 切会切错。
        """
        if not text:
            raise ContractError("作用域不能为空", hint="形如 acme/alice")
        parts = text.split("/")
        if len(parts) == 2:
            return cls(parts[0], parts[1], "default")
        if len(parts) == 3:
            return cls(parts[0], parts[1], parts[2])
        raise ContractError(
            "无法解析作用域 %r" % text,
            hint="两种合法写法：tenant/subject 或 tenant/subject/stream")


class ScopeKind:
    """常用作用域模板。只是命名糖，不改变语义。"""

    @staticmethod
    def personal(tenant: str, user: str) -> Scope:
        return Scope(tenant, user, "personal")

    @staticmethod
    def project(tenant: str, team: str, project: str) -> Scope:
        return Scope(tenant, team, project)

    @staticmethod
    def shared(tenant: str) -> Scope:
        return Scope(tenant, "_shared", "default")
