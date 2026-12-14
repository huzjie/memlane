"""store 层 —— SQLite 持久化。

只依赖 ``contract`` + 标准库 ``sqlite3``。不允许 import 上层任何模块。

三条硬规矩：

1. **所有 SQL 走参数绑定**。没有一处字符串拼 SQL（除了表名，而表名来自
   本文件的常量表，不是外部输入）。记忆系统里一段用户文本进 SQL，
   就是把整库交出去了。
2. **列名与契约字段名必须一一对应**。历史上吃过一次亏：store 写
   ``input_json``，runtime 读 ``input``，于是任务带着空输入进 handler，
   报"缺参数"而数据明明在库里。现在 ``_col()`` 做双向兜底，
   并且 schema 变更必须配一条迁移。
3. **写操作走一个事务**。atom 写入 + claim 取代 + 回执三者要么全成，
   要么全不成。半成状态是最难查的：claim 指向不存在的 atom。
"""

from __future__ import annotations

from .db import Database, connect, transaction
from .schema import MIGRATIONS, SCHEMA_VERSION, ddl_for, migrate
from .atoms import AtomStore
from .claims import ClaimStore
from .receipts import ReceiptStore
from .search import LexicalIndex
from .migrate import MigrationReport, run_migrations

__all__ = [
    "Database",
    "connect",
    "transaction",
    "AtomStore",
    "ClaimStore",
    "ReceiptStore",
    "LexicalIndex",
    "MIGRATIONS",
    "SCHEMA_VERSION",
    "ddl_for",
    "migrate",
    "MigrationReport",
    "run_migrations",
]
