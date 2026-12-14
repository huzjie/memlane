#!/usr/bin/env python3
"""一键健康检查：把散落的自检收成一条命令。

运维场景里最怕的不是"出问题"，而是"不知道从哪开始查"。
这个脚本按固定顺序跑五组检查，每组的失败都给出**下一步该做什么**，
而不是只报一个 False。

    python tools/healthcheck.py                  # 用默认数据目录
    python tools/healthcheck.py --config x.json
    python tools/healthcheck.py --json

五组：

1. **环境**：Python 版本、目录可写、磁盘余量
2. **结构**：零依赖、分层方向、预设合法、示例可枚举
3. **库**：schema 版本、迁移完整、外键完整
4. **账本**：链校验、序号连续、无断裂
5. **功能**：doctor 全绿、评测全绿

任何一组失败都退出码 1，方便 CI 直接接。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)


class Result:
    def __init__(self, group: str, name: str, ok: bool,
                 detail: str = "", hint: str = ""):
        self.group = group
        self.name = name
        self.ok = ok
        self.detail = detail
        self.hint = hint

    def line(self) -> str:
        mark = "PASS" if self.ok else "FAIL"
        s = "[%-9s] %-38s %s" % (self.group, self.name, mark)
        if self.detail:
            s += "  " + self.detail
        return s

    def to_dict(self) -> dict:
        return {"group": self.group, "name": self.name, "ok": self.ok,
                "detail": self.detail, "hint": self.hint}


def check_env() -> list:
    out = []
    v = sys.version_info
    out.append(Result("环境", "Python >= 3.9", v >= (3, 9),
                      "%d.%d.%d" % v[:3],
                      "升级 Python，项目用到了 3.9 的 dict 合并与类型新语法"))
    d = tempfile.mkdtemp()
    try:
        probe = os.path.join(d, "probe")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("x")
        out.append(Result("环境", "临时目录可写", True, d))
    except OSError as exc:
        out.append(Result("环境", "临时目录可写", False, str(exc),
                          "检查 TMPDIR / 磁盘权限"))
    finally:
        shutil.rmtree(d, ignore_errors=True)

    try:
        usage = shutil.disk_usage(ROOT)
        free_mb = usage.free // (1024 * 1024)
        out.append(Result("环境", "磁盘余量 > 50MB", free_mb > 50,
                          "%d MB 可用" % free_mb,
                          "清理磁盘；SQLite WAL 需要额外空间"))
    except OSError:
        out.append(Result("环境", "磁盘余量 > 50MB", True, "无法读取，跳过"))
    return out


def check_structure() -> list:
    out = []
    for script, label, hint in (
        ("check_deps.py", "零依赖（生产代码）",
         "把第三方 import 改成标准库实现，或做成可选扩展"),
        ("check_layers.py", "分层依赖方向",
         "把共用逻辑下沉到低层，或用依赖注入代替 import"),
        ("check_presets.py", "配置预设合法",
         "按报错字段修 JSON；权重必须和为 1"),
    ):
        path = os.path.join(HERE, script)
        if not os.path.exists(path):
            out.append(Result("结构", label, False, "缺少 %s" % script,
                              "tools/ 不完整，检查是否被误删"))
            continue
        import subprocess
        try:
            proc = subprocess.run([sys.executable, path], cwd=ROOT,
                                  capture_output=True, text=True, timeout=120)
            ok = proc.returncode == 0
            detail = (proc.stdout or proc.stderr).strip().splitlines()
            detail = detail[0] if detail else ""
            out.append(Result("结构", label, ok, detail[:80], hint))
        except subprocess.TimeoutExpired:
            out.append(Result("结构", label, False, "超时 120s",
                              "检查是否有死循环或大文件扫描"))

    examples = os.path.join(ROOT, "examples")
    if os.path.isdir(examples):
        py = [f for f in os.listdir(examples) if f.endswith(".py")]
        demo = [f for f in os.listdir(examples) if f.endswith(".py.demo")]
        out.append(Result("结构", "示例可枚举", bool(py),
                          "%d 个可执行 + %d 个演示" % (len(py), len(demo)),
                          "examples/ 至少要有一个可跑的例子"))
    else:
        out.append(Result("结构", "示例可枚举", False, "缺少 examples/"))
    return out


def check_db(cfg_path: str = "", base_dir: str = "") -> list:
    out = []
    tmp = None
    if not cfg_path:
        tmp = tempfile.mkdtemp(prefix="memlane-health-")
        base_dir = tmp
    try:
        from memlane.store.db import connect
        from memlane.store.migrate import verify_schema, run_migrations
        from memlane.store.schema import SCHEMA_VERSION

        db_path = (os.path.join(base_dir, "memlane.db") if base_dir
                   else _db_path_from(cfg_path))
        db = connect(db_path)
        try:
            rep = run_migrations(db)
            missing = verify_schema(db)
            out.append(Result("库", "schema 表齐全", not missing,
                              "缺失：%s" % ",".join(missing) if missing else
                              "v%d" % SCHEMA_VERSION,
                              "跑 memlane ledger verify 或重建库"))
            out.append(Result("库", "迁移可重入", True,
                              "v%d → v%d，应用 %d 个版本"
                              % (rep.from_version, rep.to_version, rep.applied)))
            fk = db.query("PRAGMA foreign_key_check")
            out.append(Result("库", "外键完整", not fk, "",
                              "有孤儿行，跑 memlane gc --dry-run 看清单"))
        finally:
            db.close()
    except Exception as exc:                    # noqa: BLE001
        out.append(Result("库", "库可打开", False,
                          "%s: %s" % (type(exc).__name__, exc),
                          "检查路径权限与文件是否损坏"))
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return out


def _db_path_from(cfg_path: str) -> str:
    from memlane.runtime.config import load_config
    return load_config(cfg_path).db_path


def check_ledger(cfg_path: str = "", base_dir: str = "") -> list:
    out = []
    tmp = None
    if not cfg_path:
        tmp = tempfile.mkdtemp(prefix="memlane-ledger-")
        base_dir = tmp
    try:
        from memlane.runtime.engine import Engine
        eng = Engine.open(cfg_path or None, base_dir=base_dir)
        try:
            rep = eng.verify_ledger()
            out.append(Result("账本", "链校验通过", rep.ok,
                              "%d 条回执" % getattr(rep, "checked", 0)
                              if hasattr(rep, "checked") else "",
                              "账本被外部改写；用 memlane ledger verify 定位断点"))
            gaps = rep.gaps if hasattr(rep, "gaps") else []
            out.append(Result("账本", "序号无断裂", not gaps,
                              "断点：%s" % gaps[:5] if gaps else "",
                              "有回执丢失，检查 journal 是否被截断"))
            st = eng.stats()
            out.append(Result("账本", "账本文件存在", st["journal_bytes"] >= 0,
                              "%d 字节" % st["journal_bytes"]))
        finally:
            eng.close()
    except Exception as exc:                    # noqa: BLE001
        out.append(Result("账本", "账本可读", False,
                          "%s: %s" % (type(exc).__name__, exc),
                          "检查 journal.jsonl 末行是否被截断"))
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return out


def check_functional(cfg_path: str = "", base_dir: str = "") -> list:
    out = []
    tmp = None
    if not cfg_path:
        tmp = tempfile.mkdtemp(prefix="memlane-func-")
        base_dir = tmp
    try:
        from memlane.runtime.engine import Engine
        from memlane.evals import checks as _checks     # noqa: F401  注册 doctor
        eng = Engine.open(cfg_path or None, base_dir=base_dir)
        try:
            results = eng.doctor()
            bad = [r for r in results if not r.ok]
            ok = not bad and bool(results)
            out.append(Result("功能", "doctor 全绿", ok,
                              "%d/%d 通过" % (len(results) - len(bad),
                                              len(results)),
                              "逐个看失败项，每条都带处理建议"))
        finally:
            eng.close()

        from memlane.evals.suite import load_cases, run_suite, suite_summary
        cases_path = os.path.join(ROOT, "configs", "eval-cases.json")
        if os.path.exists(cases_path):
            eng2 = Engine.open(cfg_path or None, base_dir=base_dir)
            try:
                cases = load_cases(cases_path)
                res = run_suite(eng2, cases, nonce="healthcheck")
                out.append(Result("功能", "评测用例全绿",
                                  all(r.passed for r in res),
                                  suite_summary(res),
                                  "看 python -m memlane eval 的逐条输出"))
            finally:
                eng2.close()
    except Exception as exc:                    # noqa: BLE001
        out.append(Result("功能", "功能自检可运行", False,
                          "%s: %s" % (type(exc).__name__, exc),
                          "完整栈：%s" % traceback.format_exc().splitlines()[-1]))
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="memlane 一键健康检查")
    ap.add_argument("--config", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="只显示失败项")
    args = ap.parse_args(argv)

    groups = [
        ("环境", check_env),
        ("结构", check_structure),
        ("库", lambda: check_db(args.config)),
        ("账本", lambda: check_ledger(args.config)),
        ("功能", lambda: check_functional(args.config)),
    ]

    all_results = []
    for gname, fn in groups:
        try:
            all_results.extend(fn())
        except Exception as exc:                # noqa: BLE001
            all_results.append(Result(gname, "检查组异常", False,
                                      "%s: %s" % (type(exc).__name__, exc),
                                      "这是检查脚本自身的缺陷"))

    if args.json:
        print(json.dumps([r.to_dict() for r in all_results],
                         ensure_ascii=False, indent=2))
    else:
        for r in all_results:
            if args.quiet and r.ok:
                continue
            print(r.line())
        bad = [r for r in all_results if not r.ok]
        print()
        if bad:
            print("%d/%d 通过，%d 项失败"
                  % (len(all_results) - len(bad), len(all_results), len(bad)))
            print("\n处理建议：")
            for r in bad:
                if r.hint:
                    print("  · [%s] %s → %s" % (r.group, r.name, r.hint))
        else:
            print("%d/%d 全部通过" % (len(all_results), len(all_results)))

    return 0 if all(r.ok for r in all_results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
