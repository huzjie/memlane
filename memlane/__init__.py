"""memlane —— 可溯源、可仲裁、可重放的智能体长期记忆层。

对外主入口（三行就能跑起来）：

    from memlane import Engine, Scope
    with Engine.open("memlane.json") as e:
        e.remember("部署只在周四，不要周一动生产。",
                   scope=Scope.parse("acme/alice/dev"))
        print(e.recall("部署窗口").render())

它解决的问题，一句话：**记忆系统的事故不是「检索不准」，是「两条互斥的
事实同时被检索出来，而用户不知道哪条是新的」。**

所以这里把写入单位从「文本块」改成 **claim（可仲裁的事实陈述）**：

1. 同一个 (作用域, key) 永远只有一条 ``current`` 值
2. 旧值不删，标 ``superseded``，记清「被谁取代、什么时候」
3. 每次写入留一条带链式哈希的**回执**，可重放、可审计
4. 原始对话单独存一层 append-only 的 **atom**，是追责的唯一凭据

零第三方依赖，只用 Python 标准库与 SQLite。
"""

from __future__ import annotations

from .contract.scope import Scope
from .contract.claim import Claim, ClaimKey
from .contract.atom import Atom, SourceRef
from .contract.recall import RecallQuery, RecallResult
from .runtime.engine import Engine
from .runtime.config import RuntimeConfig, load_config, save_config

__version__ = "1.0.0"
__all__ = [
    "Engine",
    "Scope",
    "Claim",
    "ClaimKey",
    "Atom",
    "SourceRef",
    "RecallQuery",
    "RecallResult",
    "RuntimeConfig",
    "load_config",
    "save_config",
    "__version__",
]
