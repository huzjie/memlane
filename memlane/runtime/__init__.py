"""runtime 层 —— 编排：把 atom / claim / 账本 / 索引串成一次完整写入。

这一层是唯一"知道全部零件"的地方。上面是 CLI 与桥接，下面都是纯部件。

一次 ``remember()`` 要做五件事，且必须在一个事务边界内一致：

    1. 写 atom（append-only）
    2. 建词法索引
    3. 抽 claim 并仲裁
    4. 追加账本（带完整可重放数据）
    5. 写回执（幂等键 + 链头）

任何一步失败就整体回滚 —— 除了账本。账本在事务之外单独 fsync，
因为"写进库但没进账本"和"进了账本但没进库"两种状态下，
后者（账本多一条）是可恢复的，前者（库多一条但无凭证）不可审计。
所以顺序固定：**先库、后账本**；账本失败则整个请求报错，下次重试时
幂等键会让库操作变成空操作。
"""

from __future__ import annotations

from .config import RuntimeConfig, load_config, save_config, DEFAULT_CONFIG
from .write import WriteOutcome, Writer
from .read import Reader
from .session import Session, SessionState
from .gc import GCReport, GarbageCollector
from .engine import Engine, BootReport

__all__ = [
    "RuntimeConfig",
    "load_config",
    "save_config",
    "DEFAULT_CONFIG",
    "Engine",
    "BootReport",
    "Writer",
    "WriteOutcome",
    "Reader",
    "Session",
    "SessionState",
    "GarbageCollector",
    "GCReport",
]
