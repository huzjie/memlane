#!/usr/bin/env python3
"""分层依赖守门：确认 import 方向没有倒流。

架构上定了五层：

    contract   ← 零 IO，纯数据结构与纯函数
      ↑
    store      ← SQLite 落盘
      ↑
    ledger / compiler
      ↑
    runtime    ← 编排
      ↑
    bridges / cli  ← 外层适配

依赖只能向上（下层不知道上层存在）。这条方向一旦断，
``contract`` 就会反过来 import ``runtime``，于是"纯数据层"
变成了"会偷偷连数据库的东西"，测试从毫秒变秒级。

用法：

    python tools/check_layers.py
    python tools/check_layers.py --json

实现方式是"看文件属于哪层 + 看它 import 了哪层"，逐行比对 rank。
比人眼看 import 靠谱，比 mypy 插件轻。
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys

# 层级定义：名字 -> (rank, 说明)。rank 越小越底层。
LAYERS = {
    "contract": (0, "纯数据与纯函数，零 IO"),
    "store": (1, "SQLite 落盘"),
    "ledger": (2, "账本与链校验"),
    "compiler": (2, "文本 → 事实"),
    "evals": (3, "自检与评测"),
    "runtime": (3, "编排：写、读、会话、GC"),
    "bridges": (4, "对外适配：MCP / HTTP"),
    "cli": (5, "命令行"),
}

# 同一层内允许互相 import 的例外。
# 例如 ledger 与 compiler 同为 rank 2，本来就不受限；
# 这里记录的是"跨 rank 但确实合理"的少数情况。
ALLOWED_BACKWARD = {
    # evals 是自检层，天生要看穿所有层来验证它们 —— 这是它的职责，
    # 不是架构漏洞。但要限定它只能被 tools/ 和 cli 调用，不能被生产路径用。
    ("evals", "contract"), ("evals", "store"), ("evals", "ledger"),
    ("evals", "compiler"), ("evals", "runtime"),
    # runtime 需要 evals 之外的一切；runtime → evals 是禁止的（见下）
}

# 明确禁止的方向，即使 rank 看起来合法。
FORBIDDEN = {
    ("runtime", "evals"): "生产路径不得依赖自检层，否则自检本身成了被测对象",
    ("store", "compiler"): "存储层不应知道提炼规则，否则换规则就要改表结构",
    ("contract", "store"): "契约层零 IO，不能反向依赖存储",
    ("contract", "runtime"): "契约层零 IO，不能反向依赖运行时",
    ("store", "runtime"): "存储层是被编排的一方，不反过来调编排",
    ("ledger", "runtime"): "账本是被编排的一方，不反过来调编排",
}


def layer_of(path: str, root: str) -> str:
    """从文件路径推断所属层。"""
    rel = os.path.relpath(path, root).replace("\\", "/")
    parts = rel.split("/")
    if len(parts) >= 2 and parts[0] in LAYERS:
        return parts[0]
    return ""


def iter_py_files(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in ("__pycache__", ".git", "build", "dist")]
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def imports_of(path: str, root: str):
    """返回 [(被 import 的层, 行号, 点分模块名)]。

    ⚠️ 这里踩过一个坑：第一版只处理绝对导入（``from memlane.x import y``），
    结果矩阵全是 0 —— 因为项目内部**几乎全用相对导入**
    （``from ..contract.claim import ClaimKey``）。检测器自己静默失效，
    比没有检测器更危险：它会给出一份"全部合规"的假报告。

    所以现在同时处理两种写法，并把相对导入的 ``level`` 还原成绝对模块路径。
    """
    with open(path, "r", encoding="utf-8") as fh:
        src = fh.read()
    try:
        tree = ast.parse(src, filename=path)
    except SyntaxError:
        return []

    src_layer = layer_of(path, root)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                # 相对导入：level=1 是同包内，level=2 是上一层
                # 文件在 memlane/<layer>/<file>.py，包路径是 memlane.<layer>
                pkg_parts = ["memlane", src_layer] if src_layer else ["memlane"]
                # level=1 → 当前包；level=2 → 上一级
                up = node.level - 1
                base = pkg_parts[:len(pkg_parts) - up] if up else pkg_parts
                if node.module:
                    base = base + node.module.split(".")
                target = target_layer(".".join(base))
                out.append((target, node.lineno, ".".join(base)))
                continue
            if not node.module:
                continue
            if node.module.startswith("memlane.") or node.module == "memlane":
                out.append((target_layer(node.module), node.lineno, node.module))
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("memlane."):
                    out.append((target_layer(a.name), node.lineno, a.name))
    return out


def target_layer(module: str) -> str:
    """``memlane.runtime.read`` -> ``runtime``"""
    parts = module.split(".")
    if len(parts) >= 2 and parts[0] == "memlane":
        return parts[1]
    return ""


def check(root: str):
    problems = []
    edges = {}
    for path in iter_py_files(root):
        src_layer = layer_of(path, root)
        if not src_layer:
            continue
        for dst_layer, lineno, module in imports_of(path, root):
            if not dst_layer or dst_layer not in LAYERS:
                continue
            if dst_layer == src_layer:
                continue
            edges[(src_layer, dst_layer)] = edges.get((src_layer, dst_layer), 0) + 1

            reason = FORBIDDEN.get((src_layer, dst_layer))
            if reason:
                problems.append({"file": path, "line": lineno,
                                 "from": src_layer, "to": dst_layer,
                                 "module": module, "why": reason})
                continue

            src_rank = LAYERS[src_layer][0]
            dst_rank = LAYERS[dst_layer][0]
            # 依赖只能向上 = 高层可以调用低层 = src_rank >= dst_rank。
            # 反过来（src_rank < dst_rank）就是低层反向依赖高层，违规：
            # 那意味着 contract 会 import runtime，于是"纯数据层"开始连数据库。
            if dst_rank > src_rank and (src_layer, dst_layer) not in ALLOWED_BACKWARD:
                problems.append({
                    "file": path, "line": lineno,
                    "from": src_layer, "to": dst_layer, "module": module,
                    "why": "%s(rank %d) 反向依赖高层 %s(rank %d)"
                           % (src_layer, src_rank, dst_layer, dst_rank)})
    return problems, edges


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="检查分层依赖方向")
    ap.add_argument("--root", default="memlane")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--graph", action="store_true", help="打印依赖矩阵")
    args = ap.parse_args(argv)

    if not os.path.isdir(args.root):
        print("找不到目录：%s" % args.root, file=sys.stderr)
        return 2

    problems, edges = check(args.root)

    if args.json:
        print(json.dumps({"problems": problems,
                          "edges": {"%s->%s" % k: v
                                    for k, v in sorted(edges.items())}},
                         ensure_ascii=False, indent=2))
        return 1 if problems else 0

    if args.graph:
        names = [n for n, _ in sorted(LAYERS.items(), key=lambda kv: kv[1][0])]
        width = max(len(n) for n in names) + 2
        print("依赖矩阵（行 = 调用方，列 = 被调用方）：\n")
        print(" " * width + "".join(n[:6].ljust(8) for n in names))
        for src in names:
            row = src.ljust(width)
            for dst in names:
                n = edges.get((src, dst), 0)
                row += ("%d" % n).ljust(8) if n else "·".ljust(8)
            print(row)
        print()

    if problems:
        print("❌ 发现 %d 处分层违规：\n" % len(problems))
        for p in problems:
            print("  %s:%d  %s → %s  (%s)"
                  % (p["file"], p["line"], p["from"], p["to"], p["module"]))
            print("      %s" % p["why"])
        print("\n修法：把共用逻辑下沉到更低层，或者用「依赖注入」"
              "把上层的对象作为参数传进去，而不是 import。")
        return 1

    print("✅ 分层检查通过：%d 条跨层依赖，方向全部正确" % len(edges))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
