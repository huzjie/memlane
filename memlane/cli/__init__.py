"""cli 层 —— 命令行入口。

一个原则：**每个命令的默认输出都要能直接给人看**。
``--json`` 留给程序。默认输出里要有结论（"新增 3 条事实"），
不能只有"OK"—— 用户跑命令是为了知道发生了什么，不是为了看退出码。
"""

from __future__ import annotations

from .main import main, build_parser

__all__ = ["main", "build_parser"]
