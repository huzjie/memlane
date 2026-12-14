"""evals 层 —— 自检、指标、回放评测。

自检（doctor）的原则：**每条断言都必须能真的失败**。

反面例子（本项目第一版真实写过）：
``check("数据库文件存在", os.path.exists(cfg.db_path))`` ——
这个检查在库为空、schema 缺失、索引全坏的情况下依然是绿的。

正面例子：
``check("取代后历史不丢", len(history) == 3)`` —— 真的插三条互斥事实，
真的数一下历史长度。它在我们改成"世代序号"之前是红的。
"""

from __future__ import annotations

from .checks import CheckResult, run_doctor
from .metrics import Metrics, compute_metrics
from .suite import EvalCase, EvalResult, run_suite, load_cases

__all__ = [
    "CheckResult",
    "run_doctor",
    "Metrics",
    "compute_metrics",
    "EvalCase",
    "EvalResult",
    "run_suite",
    "load_cases",
]
