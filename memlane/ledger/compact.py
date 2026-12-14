"""压缩（re-export 兼容层）。

真正的实现在 ``rotate.py`` —— 滚动与压缩共用同一套段命名规则，
拆成两个文件会让"哪些段归当前段管"这件事有两处定义，迟早不一致。
这里只做 re-export，保留 ``from memlane.ledger.compact import ...`` 的写法。
"""

from __future__ import annotations

from .rotate import CompactReport, compact_journal

__all__ = ["CompactReport", "compact_journal"]
