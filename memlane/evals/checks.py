"""自检套件 —— 组装与注册。

具体检查按组住在 ``evals/groups/g_*.py``，一个文件一组。这个模块只负责：

1. 定义 ``CheckResult`` 与 ``_NS``（一次运行的命名空间）
2. 按固定顺序调用各组
3. 把「跑全部检查」的函数注册进 ``runtime.engine.DOCTOR_REGISTRY``

为什么要分组拆文件：455 行一个文件时，一处失败要在长文件里翻找。
拆开后 ``g_ledger.py`` 失败，就知道该看账本，不用看召回。

两条设计约束：

1. **检查不能污染用户数据**。每条 check 用 ``__doctor__`` 作 tenant，
   并且**每次运行带一个唯一后缀**。早期实现用固定 subject 名，
   结果第二次跑 doctor 会读到上一次留下的 claim，断言"同值不产生新世代"
   直接失败 —— 自检本身不幂等，是最容易骗过自己的一类 bug。
2. **不能清理**。清理本身可能失败并掩盖真实问题；这些数据在 GC 里
   会被当作"无引用旧数据"，有天然出口。

为什么用注册表而不是让 ``Engine.doctor()`` 直接 import 本模块：
``runtime → evals`` 是反方向的依赖，被 ``tools/check_layers.py`` 禁止。
注册表把依赖反转过来，evals 主动上位，runtime 侧完全不知道 evals 存在。
若没有任何注册（比如打包漏了 evals），``doctor()`` 会抛错而不是返回空列表。
**静默全绿的检查器比没有检查器更危险。**
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, List


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    hint: str = ""
    fatal: bool = True

    def line(self) -> str:
        mark = "PASS" if self.ok else ("FAIL" if self.fatal else "WARN")
        s = "%-46s %s  %s" % (self.name, mark, self.detail)
        return s.rstrip()


class _NS:
    """一次 doctor 运行的命名空间。保证每个 check 拿到干净的作用域。"""

    def __init__(self) -> None:
        # 用时间戳 + 序号：同一进程里跑两次也不会撞
        self.stamp = "%08x" % int(time.time())
        self.n = 0

    def scope(self, tag: str):
        from ..contract.scope import Scope
        self.n += 1
        return Scope("__doctor__", "%s_%s_%d" % (tag, self.stamp, self.n),
                     "check")


def _load_groups() -> List[Callable[[Any, _NS], List[CheckResult]]]:
    """按固定顺序导入各组。

    顺序有意义：契约层先跑，它坏了后面全是噪音。虽然不会因此早退，
    但至少失败列表的头部指向根因。
    """
    from .groups import (                       # noqa: WPS433
        g_budget,
        g_claims,
        g_contract,
        g_gc_safety,
        g_idempotency,
        g_index,
        g_isolation,
        g_ledger,
        g_recall,
        g_store,
    )
    return [
        g_contract.check_contract,
        g_store.check_store,
        g_claims.check_claims,
        g_recall.check_recall,
        g_ledger.check_ledger,
        g_isolation.check_scope_isolated,
        g_budget.check_budget,
        g_index.check_index,
        g_idempotency.check_idempotency,
        g_gc_safety.check_gc_safety,
    ]


def run_doctor(engine: Any) -> List[CheckResult]:
    """跑全部检查。任何一组抛异常都记成一条失败，不中断其它组。"""
    ns = _NS()
    out: List[CheckResult] = []
    for fn in _load_groups():
        try:
            out.extend(fn(engine, ns))
        except Exception as exc:                # noqa: BLE001
            out.append(CheckResult(
                "自检组 %s 异常" % fn.__name__, False,
                "%s: %s" % (type(exc).__name__, exc),
                "这是自检本身的缺陷，请提 issue"))
    return out


def _doctor_group(engine: Any) -> List[CheckResult]:
    """给 ``Engine.doctor()`` 用的注册入口。"""
    return run_doctor(engine)


def register_into(registry: List[Any]) -> None:
    """把本模块的检查组挂到给定的注册表上（幂等）。"""
    if _doctor_group not in registry:
        registry.append(_doctor_group)


# 导入即注册。放在模块末尾，保证 run_doctor 已经定义好。
try:                                            # pragma: no cover - 循环安全
    from ..runtime.engine import DOCTOR_REGISTRY as _REG
    register_into(_REG)
except Exception:                               # noqa: BLE001
    # 单独 import evals.checks 而不先建 engine 是完全合法的用法，
    # 这时注册失败不该让整个模块挂掉。
    pass
