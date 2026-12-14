#!/usr/bin/env python3
"""一条命令跑完所有门禁。

CI 跑的就是这些。提交前跑一遍，能省掉一次失败的构建。

用法::

    python scripts/verify_all.py
    python scripts/verify_all.py --fast   # 跳过示例和健康检查

为什么要有这个脚本而不是直接用 Makefile：Windows 上 make 不一定装了，
而 Python 一定装了。CI 的 lint job 也跑同样的东西，两边的口径必须一致。
"""

import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def _run(name, argv, cwd=ROOT):
    """跑一条命令，返回 (ok, elapsed, tail)。"""
    started = time.time()
    proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    elapsed = time.time() - started
    output = (proc.stdout or "") + (proc.stderr or "")
    tail = "\n".join(output.strip().splitlines()[-4:])
    return proc.returncode == 0, elapsed, tail


GATES = [
    ("单元测试", [PY, "-m", "unittest", "discover", "-s", "tests", "-q"]),
    ("doctor 自检", [PY, "-m", "memlane", "doctor"]),
    ("评测用例", [PY, "-m", "memlane", "eval",
                  "--cases", "configs/eval-cases.json"]),
    ("零依赖", [PY, "tools/check_deps.py"]),
    ("分层方向", [PY, "tools/check_layers.py"]),
    ("配置预设", [PY, "tools/check_presets.py"]),
    ("规则文档同步", [PY, "tools/gen_rules_doc.py", "--check"]),
]

SLOW_GATES = [
    ("健康检查", [PY, "tools/healthcheck.py"]),
]


def _run_examples():
    """逐个跑示例。任何一个非零退出就算失败。"""
    started = time.time()
    example_dir = os.path.join(ROOT, "examples")
    names = sorted(n for n in os.listdir(example_dir) if n.endswith(".py"))
    failed = []
    for name in names:
        proc = subprocess.run([PY, os.path.join(example_dir, name)],
                              cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            tail = "\n".join(((proc.stdout or "") + (proc.stderr or ""))
                             .strip().splitlines()[-3:])
            failed.append((name, tail))
    elapsed = time.time() - started
    if failed:
        detail = "\n".join("%s: %s" % (n, t) for n, t in failed)
        return False, elapsed, detail
    return True, elapsed, "%d 个示例全部通过" % len(names)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast", action="store_true",
                        help="跳过示例与健康检查")
    args = parser.parse_args(argv)

    gates = list(GATES)
    if not args.fast:
        gates.extend(SLOW_GATES)

    results = []
    for name, argv_list in gates:
        ok, elapsed, tail = _run(name, argv_list)
        results.append((name, ok, elapsed, tail))
        print("%-16s %s  %.1fs" % (name, "PASS" if ok else "FAIL", elapsed))
        if not ok:
            print("  " + tail.replace("\n", "\n  "))

    if not args.fast:
        ok, elapsed, tail = _run_examples()
        results.append(("示例", ok, elapsed, tail))
        print("%-16s %s  %.1fs" % ("示例", "PASS" if ok else "FAIL", elapsed))
        if not ok:
            print("  " + tail.replace("\n", "\n  "))

    failed = [r for r in results if not r[1]]
    total = sum(r[2] for r in results)
    print("\n%d/%d 通过，总耗时 %.1fs"
          % (len(results) - len(failed), len(results), total))
    if failed:
        print("失败项：" + "、".join(r[0] for r in failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
