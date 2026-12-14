"""衰减曲线。

记忆不是"有效 / 失效"，是"多可信"。用户三个月前说"我们用 MySQL"，
现在说"迁到 PostgreSQL 了" —— 前者不该被删（历史追责要用），
但它排在后面。

四条曲线，都归一到 1.0 起步：

- ``exponential``  e^(-λt)，λ=ln2/half_life。通用默认
- ``power``        (1+t/h)^-1，长尾更肥。适合"偏好"类（很久以前的偏好依然半有效）
- ``step``         t<half → 1，否则 floor。适合"规章"类（一旦过期就完全不算数）
- ``none``         恒 1。适合"已锁定的决策"

**只影响排序，不影响是否返回。** 这是刻意设计：把"遗忘"做成硬删除，
用户找不到就认为系统丢数据了。真正的删除只发生在两层：显式 delete，
和 GC 的容量回收（且默认 dry-run）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict

from .errors import ContractError

_KINDS = ("exponential", "power", "step", "none")


class DecayKind:
    EXPONENTIAL = "exponential"
    POWER = "power"
    STEP = "step"
    NONE = "none"
    ALL = _KINDS


@dataclass(frozen=True)
class Decay:
    """一条记忆的衰减配置。"""

    kind: str = DecayKind.EXPONENTIAL
    half_life_seconds: float = 30 * 86400.0
    floor: float = 0.05

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ContractError(
                "未知衰减类型 %r" % (self.kind,),
                hint="可选：%s" % ", ".join(_KINDS))
        if not isinstance(self.half_life_seconds, (int, float)):
            raise ContractError(
                "half_life_seconds 必须是数字，收到 %r"
                % (type(self.half_life_seconds).__name__,),
                hint="传 86400 表示一天，不要传字符串 '1d'")
        if self.half_life_seconds <= 0:
            raise ContractError(
                "half_life_seconds 必须为正",
                hint="想让记忆永不衰减请用 kind='none'")
        if not (0.0 <= self.floor < 1.0):
            raise ContractError(
                "floor 必须在 [0, 1) 内",
                hint="floor=1 会让所有记忆永远等分，等于没有衰减")

    def score(self, age_seconds: float) -> float:
        """按年龄给出 [floor, 1] 的分数。

        ``age_seconds`` 为负（系统时间回拨、记录来自未来）时按 0 处理 ——
        回拨一次就让一批记忆排到最前，比"忽略新记忆"更危险。
        """
        if age_seconds < 0:
            age_seconds = 0.0
        if self.kind == DecayKind.NONE:
            return 1.0
        h = float(self.half_life_seconds)
        if self.kind == DecayKind.EXPONENTIAL:
            raw = math.exp(-math.log(2.0) * age_seconds / h)
        elif self.kind == DecayKind.POWER:
            raw = 1.0 / (1.0 + age_seconds / h)
        else:  # step
            raw = 1.0 if age_seconds < h else 0.0
        return max(self.floor, min(1.0, raw))

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind,
                "half_life_seconds": self.half_life_seconds,
                "floor": self.floor}

    @classmethod
    def from_dict(cls, data: Any) -> "Decay":
        if isinstance(data, Decay):
            return data
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ContractError(
                "decay 必须是 dict", hint="{'kind':'exponential','half_life_seconds':86400}")
        return cls(kind=str(data.get("kind", DecayKind.EXPONENTIAL)),
                   half_life_seconds=float(data.get("half_life_seconds",
                                                  30 * 86400.0)),
                   floor=float(data.get("floor", 0.05)))

    @classmethod
    def preset(cls, name: str) -> "Decay":
        """几档命名预设，避免用户手算 half_life。"""
        table = {
            "fast": (DecayKind.EXPONENTIAL, 3 * 86400.0, 0.0),
            "normal": (DecayKind.EXPONENTIAL, 30 * 86400.0, 0.05),
            "slow": (DecayKind.EXPONENTIAL, 180 * 86400.0, 0.10),
            "preference": (DecayKind.POWER, 90 * 86400.0, 0.15),
            "policy": (DecayKind.STEP, 365 * 86400.0, 0.0),
            # pinned 不能写 floor=1.0：__post_init__ 要求 floor < 1（否则
            # "永不衰减"和"没有任何衰减"分不清）。真正的永不衰减由
            # kind='none' 表达，floor 无关。
            "pinned": (DecayKind.NONE, 86400.0, 0.99),
        }
        if name not in table:
            raise ContractError(
                "未知衰减预设 %r" % (name,),
                hint="可选：%s" % ", ".join(sorted(table)))
        k, h, f = table[name]
        return cls(k, h, f)


def half_life_score(half_lives: float) -> float:
    """过了 N 个半衰期后剩余多少。纯函数，给文档与测试做对照。"""
    if half_lives < 0:
        raise ContractError("半衰期个数不能为负")
    return math.exp(-math.log(2.0) * half_lives)
