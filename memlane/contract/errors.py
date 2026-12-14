"""错误体系。

设计原则：**错误类型即处理策略**。

三个类层次刻意分开，因为它们会被不同的人 catch：

- ``ContractError``  —— 调用方写错了，必须让调用方看到原样
- ``StoreError``     —— 存储层问题，可以重试
- ``LedgerGap``      —— 账本出现空洞，**必须停机**，不许静默续写

最关键的约束：``LedgerGap`` 不能被"兜底 catch Exception"吃掉。
一旦吃掉，账本继续往下写，空洞被永久掩盖，事后无法审计。
"""

from __future__ import annotations


class MemlaneError(Exception):
    """所有本系统错误的根。"""

    hint = ""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        if hint:
            self.hint = hint

    def with_hint(self) -> str:
        if not self.hint:
            return self.message
        return "%s\n  ↳ 怎么办：%s" % (self.message, self.hint)


# --- 契约层 ---------------------------------------------------------------

class ContractError(MemlaneError):
    """调用参数或数据结构不符合契约。"""

    hint = "检查字段名与类型；契约以 memlane/contract 为准，不要自己拼字段名"


class ClaimConflict(ContractError):
    """同一个 claim key 出现互斥的两个值，且调用方要求严格模式。"""

    hint = "用 ClaimSet.merge() 走仲裁流程，或显式传 on_conflict='last_wins'"


class VerifyMismatch(ContractError):
    """账本记录的摘要与重算结果不一致 —— 内容被改过。"""

    hint = "不要修账本，先查是谁在账本目录外写文件；可用 'memlane ledger diff' 定位"


# --- 存储层 ---------------------------------------------------------------

class StoreError(MemlaneError):
    """存储层读写失败。可重试。"""

    hint = "检查 sqlite 文件权限与磁盘空间；'memlane doctor' 会做一次完整体检"


# --- 账本层 ---------------------------------------------------------------

class LedgerCorrupt(MemlaneError):
    """账本文件无法解析。"""

    hint = "保留现场；'memlane ledger verify' 会指出第一处坏行"


class LedgerGap(MemlaneError):
    """序号不连续 —— 有记录丢了，或写入被中断。

    这是唯一要求**停机**的错误。续写的后果：审计链断裂且无人知道。
    """

    hint = (
        "立刻停止写入。用 'memlane ledger verify --from N' 确认丢失区间；"
        "从上游重放这段区间，不要手工补编号"
    )
