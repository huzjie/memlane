"""运行时配置。

用 JSON 而不是 YAML/TOML，理由是零依赖。JSON 不支持注释，
所以把"为什么这么配"写进 ``notes`` 数组 —— 回头看这不是妥协：
审批界面和 doctor 都需要展示理由，理由本来就该是数据。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..contract.decay import Decay
from ..contract.errors import ContractError


@dataclass
class RuntimeConfig:
    """一个 memlane 实例的全部可调参数。"""

    # 实例标识。**同一个库的多个实例必须用同一个 id** ——
    # 幂等键用它做盐，id 不同则"同一个请求"会被算成两个，重试就写两遍。
    instance_id: str = "default"

    # 存储位置
    db_path: str = "data/memlane.db"
    journal_path: str = "data/journal.jsonl"
    # 默认作用域（CLI 未指定时使用）
    tenant: str = "default"
    subject: str = "default"
    stream: str = "default"

    # 召回
    recall_budget: int = 1200
    recall_limit: int = 50
    recall_strategy: str = "hybrid"
    min_score: float = 0.0
    # 每条记忆在总分里的权重（相关性 vs 新鲜度）
    w_relevance: float = 0.65
    w_decay: float = 0.25
    w_claim: float = 0.10

    # 衰减曲线。**这是全局默认**，单条 atom 可以用 meta["decay"] 覆盖。
    #
    # ⚠️ 这个字段曾经不存在。configs/presets/*.json 里写着完整的
    # decay 段，但 RuntimeConfig 没有对应字段，于是：
    #   · from_dict 严格校验未知字段 → 预设文件直接加载失败（运气好）
    #   · 或者被手工忽略 → 改了配置排序不变（运气差）
    # 更糟的是 reader 里硬编码了 30 天指数，读配置的路径压根没写。
    # 现在补上，并且 reader 优先用它。
    decay: "Decay" = field(default_factory=lambda: Decay(
        "exponential", 30 * 86400.0, 0.05))

    # 提炼
    auto_extract: bool = True
    extract_domain: str = "general"
    min_confidence: float = 0.55

    # 账本
    journal_fsync: bool = True
    rotate_bytes: int = 8 * 1024 * 1024
    verify_on_open: bool = False

    # GC
    gc_dry_run: bool = True
    gc_max_atoms_per_scope: int = 20000
    gc_min_age_days: int = 90

    notes: List[str] = field(default_factory=list)

    def resolve(self, base: str) -> "RuntimeConfig":
        """把相对路径解析到 base 下。返回新对象，不改自身。"""
        def _abs(p: str) -> str:
            return p if os.path.isabs(p) else os.path.join(base, p)
        clone = RuntimeConfig(**{k: v for k, v in self.__dict__.items()})
        clone.db_path = _abs(self.db_path)
        clone.journal_path = _abs(self.journal_path)
        clone.notes = list(self.notes)
        return clone

    def validate(self) -> List[str]:
        problems: List[str] = []
        if self.recall_budget <= 0:
            problems.append("recall_budget 必须为正")
        if self.recall_limit <= 0:
            problems.append("recall_limit 必须为正")
        total = self.w_relevance + self.w_decay + self.w_claim
        if abs(total - 1.0) > 0.01:
            problems.append(
                "权重之和应为 1.0，实际 %.2f（会影响分数可比性）" % total)
        if not (0.0 <= self.min_confidence <= 1.0):
            problems.append("min_confidence 必须在 [0,1]")
        if self.rotate_bytes < 64 * 1024:
            problems.append("rotate_bytes 小于 64KB 会导致频繁滚动")
        if self.gc_dry_run is False:
            problems.append("gc_dry_run=false：GC 会真的删除旧记录，确认后请忽略本提示")
        return problems

    def to_dict(self) -> Dict[str, Any]:
        d = dict(self.__dict__, notes=list(self.notes))
        d["decay"] = self.decay.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RuntimeConfig":
        known = {f for f in cls.__dataclass_fields__}
        unknown = [k for k in data if k not in known]
        if unknown:
            raise ContractError(
                "配置里有未知字段：%s" % ", ".join(sorted(unknown)),
                hint="拼错字段名不会报错时会静默用默认值，所以这里严格校验")
        cfg = cls()
        for k, v in data.items():
            if k == "decay":
                # 接受 {"kind":..., "half_life_seconds":..., "floor":...}
                # 也接受已经构造好的 Decay 对象。JSON 里只可能是字典，
                # 但代码里 from_dict 也可能被直接喂对象，两种都接。
                setattr(cfg, k, v if isinstance(v, Decay) else Decay.from_dict(v))
                continue
            setattr(cfg, k, v)
        return cfg

    @classmethod
    def from_preset(cls, data: Dict[str, Any]) -> "RuntimeConfig":
        """从 ``configs/presets/*.json`` 的**嵌套结构**构造。

        预设文件是给人看、给人改的，所以刻意用分组写法：

            {"name": ..., "title": ..., "description": ...,
             "weights": {"relevance": .65, "decay": .25, "claim": .10},
             "recall":  {"budget_tokens": 1200, "strategy": "hybrid", ...},
             "decay":   {"kind": "exponential", ...},
             "gc":      {"dry_run": true, ...}}

        而 ``RuntimeConfig`` 是扁平字段（``w_relevance`` / ``recall_budget``）。
        两者形状不同，需要一个显式映射 —— 这不是"多写一个方法"，
        而是**把两套用途不同的结构分开**：预设是分发格式，Config 是运行时格式。
        混成一个的代价是字段名要迁就两拨使用者，最后两边都别扭。
        """
        cfg = cls()
        cfg.notes = list(data.get("notes") or [])
        for key in ("tenant", "subject", "stream", "instance_id",
                    "db_path", "journal_path"):
            if key in data:
                setattr(cfg, key, data[key])

        w = data.get("weights") or {}
        for src, dst in (("relevance", "w_relevance"),
                         ("decay", "w_decay"), ("claim", "w_claim")):
            if src in w:
                setattr(cfg, dst, float(w[src]))

        r = data.get("recall") or {}
        for src, dst in (("budget_tokens", "recall_budget"),
                         ("limit", "recall_limit"),
                         ("strategy", "recall_strategy"),
                         ("min_score", "min_score")):
            if src in r:
                setattr(cfg, dst, r[src])

        if "decay" in data:
            cfg.decay = Decay.from_dict(data["decay"])

        g = data.get("gc") or {}
        if "dry_run" in g:
            cfg.gc_dry_run = bool(g["dry_run"])
        if "keep_recent_per_scope" in g:
            cfg.gc_max_atoms_per_scope = int(g["keep_recent_per_scope"])
        if "orphan_grace_seconds" in g:
            cfg.gc_min_age_days = max(0, int(g["orphan_grace_seconds"]) // 86400)

        if "verbose" in data:
            cfg.notes = cfg.notes + ["verbose=%s" % data["verbose"]]
        # 预设里可能有描述用的元信息，不进运行时
        return cfg

    @classmethod
    def load_preset(cls, path: str) -> "RuntimeConfig":
        """直接加载一个预设文件。"""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ContractError("预设根必须是对象")
        return cls.from_preset(data)


def load_config(path: str) -> RuntimeConfig:
    if not os.path.exists(path):
        raise ContractError("配置文件不存在：%s" % path,
                           hint="用 'memlane init' 生成一份默认配置")
    with open(path, "r", encoding="utf-8") as f:
        try:
            data = json.load(f)
        except ValueError as exc:
            raise ContractError(
                "配置不是合法 JSON：%s" % exc,
                hint="JSON 不支持注释；把理由写进 notes 数组") from exc
    if not isinstance(data, dict):
        raise ContractError("配置根必须是对象")
    return RuntimeConfig.from_dict(data)


def save_config(cfg: RuntimeConfig, path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg.to_dict(), f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")


DEFAULT_CONFIG = RuntimeConfig(
    notes=[
        "w_relevance/w_decay/w_claim 三者相加必须为 1，否则分数跨实例不可比",
        "recall_budget 单位为 token；1200 大约能放 8-12 条中等长度的记忆",
        "journal_fsync=true 的代价是每次写多 1-3ms，换来掉电不丢最后一条",
        "gc_dry_run=true 是默认值：GC 只列出候选，不真删",
    ])
