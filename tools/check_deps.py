#!/usr/bin/env python3
"""零依赖守门：扫 AST 确认生产代码没有引入第三方包。

为什么值得单独写一个工具，而不是靠人眼 review：

1. **这条约束会被慢慢侵蚀**。今天有人 ``import numpy`` 做个小统计，
   明天有人 ``import requests`` 拉个配置，半年后这个"零依赖记忆层"
   就变成了"要装十个包的记忆层"。靠人看是看不住的。
2. **CI 里能拦住**。放进 pre-commit / GitHub Actions，比写在
   CONTRIBUTING.md 里强一百倍。

用法：

    python tools/check_deps.py            # 检查，有问题退出码 1
    python tools/check_deps.py --json     # 机器可读输出

只扫 ``memlane/`` 下的生产代码。``tests/`` 和 ``tools/`` 自己不受限
（测试里用点什么都行，反正不随包分发）。
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys

# 标准库白名单。刻意用显式清单而不是 ``sys.stdlib_module_names``：
# 后者在 3.10+ 才有，而且会把一些"技术上在标准库但明显不该用"的模块
# （如 ``tkinter``）也放进来 —— 显式清单本身就是一份技术决策记录。
STDLIB = frozenset("""
__future__ abc argparse array ast asyncio atexit base64 binascii bisect
builtins bz2 calendar cmath codecs collections colorsys compileall
concurrent configparser contextlib copy copyreg csv ctypes dataclasses
datetime decimal difflib dis doctest email enum errno faulthandler fcntl
filecmp fileinput fnmatch fractions functools gc getopt getpass gettext
glob gzip hashlib heapq hmac html http imaplib importlib inspect io
ipaddress itertools json keyword linecache locale logging lzma mailbox
math mimetypes mmap multiprocessing numbers operator os pathlib pickle
pkgutil platform plistlib poplib pprint profile pty queue quopri random
re readline reprlib resource secrets select selectors shlex shutil
signal site smtplib socket socketserver sqlite3 ssl stat statistics
string stringprep struct subprocess sys sysconfig tarfile tempfile
textwrap threading time timeit token tokenize traceback tracemalloc
types typing unicodedata unittest urllib uuid venv warnings wave
weakref webbrowser xml zipfile zipimport zlib
""".split())

# 允许但从 3.11 才有 / 需要留意的模块，单列出来方便日后出问题时定位
VERSION_SENSITIVE = {
    "tomllib": "3.11+",
    "exceptiongroup": "3.11+",
}

ALLOWED_LOCAL = {"memlane"}


def iter_py_files(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in ("__pycache__", ".git", ".mypy_cache",
                                    ".pytest_cache", "build", "dist")]
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def module_root(name: str) -> str:
    return name.split(".")[0]


def scan_file(path: str):
    """返回 (违规列表, 可疑的版本敏感模块列表)。"""
    with open(path, "r", encoding="utf-8") as fh:
        src = fh.read()
    try:
        tree = ast.parse(src, filename=path)
    except SyntaxError as exc:
        return [{"file": path, "line": exc.lineno or 0, "module": "<syntax>",
                 "why": "无法解析：%s" % exc.msg}], []

    bad, sensitive = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = module_root(alias.name)
                if root in STDLIB or root in ALLOWED_LOCAL:
                    if root in VERSION_SENSITIVE:
                        sensitive.append({"file": path, "line": node.lineno,
                                          "module": root,
                                          "need": VERSION_SENSITIVE[root]})
                    continue
                bad.append({"file": path, "line": node.lineno,
                            "module": alias.name,
                            "why": "第三方依赖（生产代码要求零依赖）"})
        elif isinstance(node, ast.ImportFrom):
            if node.level:            # 相对导入，属于包内
                continue
            if not node.module:
                continue
            root = module_root(node.module)
            if root in STDLIB or root in ALLOWED_LOCAL:
                if root in VERSION_SENSITIVE:
                    sensitive.append({"file": path, "line": node.lineno,
                                      "module": root,
                                      "need": VERSION_SENSITIVE[root]})
                continue
            bad.append({"file": path, "line": node.lineno,
                        "module": node.module,
                        "why": "第三方依赖（生产代码要求零依赖）"})
    return bad, sensitive


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="检查生产代码是否引入了第三方依赖")
    ap.add_argument("--root", default="memlane", help="要扫描的目录")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    if not os.path.isdir(args.root):
        print("找不到目录：%s" % args.root, file=sys.stderr)
        return 2

    violations, sensitive, files = [], [], 0
    for path in iter_py_files(args.root):
        files += 1
        bad, sens = scan_file(path)
        violations.extend(bad)
        sensitive.extend(sens)

    if args.json:
        print(json.dumps({"files": files, "violations": violations,
                          "version_sensitive": sensitive},
                         ensure_ascii=False, indent=2))
        return 1 if violations else 0

    if violations:
        print("❌ 发现 %d 处第三方依赖：\n" % len(violations))
        for v in violations:
            print("  %s:%d  import %s" % (v["file"], v["line"], v["module"]))
            print("      %s" % v["why"])
        print("\n修法：把这段逻辑改成标准库实现，或者移到可选的"
              " ``bridges/`` 扩展里并做成延迟导入。")
        return 1

    print("✅ 零依赖检查通过：%d 个文件，无第三方 import" % files)
    if sensitive:
        print("\nℹ️  以下模块对 Python 版本敏感，部署时注意底版：")
        for s in sensitive:
            print("  %s:%d  %s 需要 %s" % (s["file"], s["line"],
                                          s["module"], s["need"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
