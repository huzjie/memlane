#!/usr/bin/env python3
"""规模审计报告：把"这个项目到底有多大"变成可复现的数字。

为什么需要它：

项目自述里最容易被注水的东西就是规模数字。写"几百个文件""上万行代码"
很容易，但一核对就露馅。所以把统计做成脚本，任何人跑一遍都能得到
同一个数，README 和 project.json 里的数字也就有了出处。

统计口径（每个都写清楚，避免口径漂移）：

- **文件数**：排除 ``__pycache__`` / ``.git`` / ``data/`` / ``build/``
- **代码行**：排除空行与纯注释行，只算有效代码
- **模块数**：``memlane/`` 下的 ``.py`` 文件
- **测试数**：``tests/`` 下的 ``test_*`` 方法数（用 AST 数，不跑）
- **文档字数**：``docs/`` + 根目录 md，按中英文混合计字

    python tools/audit_report.py
    python tools/audit_report.py --json
    python tools/audit_report.py --md > docs/audit.md
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

SKIP_DIRS = {"__pycache__", ".git", "build", "dist", ".mypy_cache",
             ".pytest_cache", ".idea", ".vscode", "node_modules"}


def walk(root: str, exts=None, skip_extra=()):
    skip = set(SKIP_DIRS) | set(skip_extra)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        for fn in sorted(filenames):
            if exts and not fn.endswith(tuple(exts)):
                continue
            yield os.path.join(dirpath, fn)


def count_code_lines(path: str) -> dict:
    """统计有效代码行 / 注释行 / 空行。"""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            lines = fh.readlines()
    except OSError:
        return {"code": 0, "comment": 0, "blank": 0, "total": 0}
    code = comment = blank = 0
    in_doc = False
    doc_quote = ""
    for raw in lines:
        s = raw.strip()
        if not s:
            blank += 1
            continue
        if in_doc:
            comment += 1
            if doc_quote in s:
                in_doc = False
            continue
        if s.startswith("#"):
            comment += 1
            continue
        m = re.match(r'^([rubfRUBF]*)("""|\'\'\')', s)
        if m:
            q = m.group(2)
            # 单行三引号
            rest = s[m.end():]
            if q in rest:
                comment += 1
                continue
            in_doc, doc_quote = True, q
            comment += 1
            continue
        code += 1
    return {"code": code, "comment": comment, "blank": blank,
            "total": len(lines)}


def count_tests(path: str) -> int:
    """用 AST 数 ``test_*`` 方法，不用跑测试。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
    except (OSError, SyntaxError):
        return 0
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test"):
                n += 1
    return n


def count_words(path: str) -> int:
    """中英混排计字：中文按字算，英文按词算。"""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
    except OSError:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    words = len(re.findall(r"[A-Za-z][A-Za-z0-9_\-]*", text))
    return cjk + words


def collect() -> dict:
    pkg_dir = os.path.join(ROOT, "memlane")
    test_dir = os.path.join(ROOT, "tests")
    docs_dir = os.path.join(ROOT, "docs")
    examples_dir = os.path.join(ROOT, "examples")
    tools_dir = os.path.join(ROOT, "tools")
    configs_dir = os.path.join(ROOT, "configs")

    # --- 生产代码 ---
    pkg_files = list(walk(pkg_dir, [".py"]))
    pkg_lines = {"code": 0, "comment": 0, "blank": 0, "total": 0}
    by_layer = {}
    for p in pkg_files:
        c = count_code_lines(p)
        for k in pkg_lines:
            pkg_lines[k] += c[k]
        rel = os.path.relpath(p, pkg_dir).replace("\\", "/")
        layer = rel.split("/")[0] if "/" in rel else "(root)"
        d = by_layer.setdefault(layer, {"files": 0, "code": 0})
        d["files"] += 1
        d["code"] += c["code"]

    # --- 测试 ---
    test_files = list(walk(test_dir, [".py"]))
    tests = 0
    test_lines = 0
    for p in test_files:
        tests += count_tests(p)
        test_lines += count_code_lines(p)["code"]

    # --- 示例 / 工具 ---
    ex_files = list(walk(examples_dir, [".py", ".demo"]))
    tool_files = list(walk(tools_dir, [".py"]))

    # --- 配置 ---
    cfg_files = list(walk(configs_dir, [".json"]))
    presets = list(walk(os.path.join(configs_dir, "presets"), [".json"]))
    schemas = list(walk(os.path.join(configs_dir, "schemas"), [".json"]))

    # --- 文档 ---
    md_files = list(walk(docs_dir, [".md"]))
    root_md = [p for p in walk(ROOT, [".md"], skip_extra=("docs",))]
    words = sum(count_words(p) for p in md_files + root_md)

    # --- 部署 ---
    deploy_dir = os.path.join(ROOT, "deploy")
    deploy_files = list(walk(deploy_dir)) if os.path.isdir(deploy_dir) else []
    ci_dir = os.path.join(ROOT, ".github", "workflows")
    ci_files = list(walk(ci_dir)) if os.path.isdir(ci_dir) else []

    # --- 全项目文件数 ---
    all_files = [p for p in walk(ROOT, skip_extra=("data", "archive"))]

    return {
        "package": {
            "modules": len(pkg_files),
            "lines": pkg_lines,
            "by_layer": by_layer,
        },
        "tests": {"files": len(test_files), "cases": tests, "code_lines": test_lines},
        "examples": {"count": len(ex_files)},
        "tools": {"count": len(tool_files)},
        "configs": {"files": len(cfg_files), "presets": len(presets),
                    "schemas": len(schemas)},
        "docs": {"files": len(md_files) + len(root_md), "words": words,
                 "docs_only": len(md_files)},
        "deploy": {"files": len(deploy_files), "ci": len(ci_files)},
        "total_files": len(all_files),
    }


def to_markdown(d: dict) -> str:
    p = d["package"]
    L = p["lines"]
    rows = [
        ("生产代码模块", "%d 个" % p["modules"]),
        ("生产代码有效行", "%d 行" % L["code"]),
        ("注释 / 文档字符串行", "%d 行" % L["comment"]),
        ("单元测试", "%d 个用例 / %d 个文件" % (d["tests"]["cases"],
                                              d["tests"]["files"])),
        ("可运行示例", "%d 个" % d["examples"]["count"]),
        ("自检工具", "%d 个" % d["tools"]["count"]),
        ("配置预设", "%d 套" % d["configs"]["presets"]),
        ("JSON Schema", "%d 份" % d["configs"]["schemas"]),
        ("文档", "%d 篇 / 约 %d 字" % (d["docs"]["files"], d["docs"]["words"])),
        ("部署与 CI 文件", "%d 个（CI %d 套）" % (d["deploy"]["files"],
                                                d["deploy"]["ci"])),
        ("仓库文件总数", "%d 个" % d["total_files"]),
    ]
    out = ["# 规模审计", "",
           "以下数字由 `python tools/audit_report.py` 生成，可复现。", "",
           "| 项目 | 数量 |", "| --- | --- |"]
    for k, v in rows:
        out.append("| %s | %s |" % (k, v))
    out += ["", "## 按层分布（生产代码）", "",
            "| 层 | 模块 | 有效行 |", "| --- | --- | --- |"]
    for layer in sorted(p["by_layer"], key=lambda x: -p["by_layer"][x]["code"]):
        d2 = p["by_layer"][layer]
        out.append("| %s | %d | %d |" % (layer, d2["files"], d2["code"]))
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="统计项目规模")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--md", action="store_true")
    args = ap.parse_args(argv)

    data = collect()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.md:
        print(to_markdown(data))
    else:
        print(to_markdown(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
