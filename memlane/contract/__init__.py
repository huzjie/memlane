"""contract 层 —— 纯数据契约，零 IO、零内部依赖。

为什么单独拆一层：记忆系统的核心错误几乎都不是"算法不够好"，而是
**不同层对同一个字段的理解不一致**。store 里叫 ``text_json``、runtime 里
叫 ``text``、视图层只认其中一种 —— 于是数据在库里、模型看到空数组，
而且不报错。把契约钉死成唯一权威，其它层只能引用，不许自己拼字段名。

本层只允许 import 标准库（见 tools/check_layers.py）。
"""

from __future__ import annotations

from .atom import Atom, AtomKind, SourceRef, AtomStatus
from .canon import canonical_json, stable_hash, stable_hash_uint32
from .claim import Claim, ClaimKey, ClaimSet
from .decay import Decay, DecayKind, half_life_score
from .errors import (
    ClaimConflict,
    ContractError,
    LedgerCorrupt,
    LedgerGap,
    StoreError,
    VerifyMismatch,
)
from .receipt import Receipt, ReceiptAction
from .recall import RecallQuery, RecallResult
from .scope import Scope, ScopeKind
from .timeutil import (
    DAY,
    HOUR,
    MINUTE,
    iso_now,
    parse_iso,
    seconds_between,
)

__all__ = [
    "Atom",
    "AtomKind",
    "AtomStatus",
    "SourceRef",
    "Claim",
    "ClaimKey",
    "ClaimSet",
    "Decay",
    "DecayKind",
    "half_life_score",
    "Scope",
    "ScopeKind",
    "Receipt",
    "ReceiptAction",
    "RecallQuery",
    "RecallResult",
    "ContractError",
    "ClaimConflict",
    "StoreError",
    "LedgerCorrupt",
    "LedgerGap",
    "VerifyMismatch",
    "canonical_json",
    "stable_hash",
    "stable_hash_uint32",
    "iso_now",
    "parse_iso",
    "seconds_between",
    "MINUTE",
    "HOUR",
    "DAY",
]
