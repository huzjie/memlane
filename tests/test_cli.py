"""CLI 测试。

CLI 是用户第一接触面，所以测的是「输出里有没有用户需要的结论」，
而不只是退出码。反例：``cmd`` 返回 0 但屏幕上一片空白 —— 用户会以为
命令没生效。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, ".")

from memlane.cli.main import main


class CLICase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="memlane_cli_")
        self.cfg = os.path.join(self.tmp, "memlane.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv) + ["--config", self.cfg])
        return code, out.getvalue(), err.getvalue()

    def init(self):
        return self.run_cli("init", "--dir", self.tmp)

    def test_init(self):
        code, out, _ = self.init()
        self.assertEqual(code, 0)
        self.assertIn("已初始化", out)
        self.assertTrue(os.path.exists(self.cfg))

    def test_init_twice_safe(self):
        self.init()
        code, out, _ = self.init()
        self.assertEqual(code, 0)
        self.assertIn("已存在", out)

    def test_remember(self):
        self.init()
        code, out, _ = self.run_cli("remember", "部署只在周四。",
                                    "--scope", "a/b/c")
        self.assertEqual(code, 0)
        self.assertIn("deploy.window", out)

    def test_remember_needs_text(self):
        self.init()
        code, _, err = self.run_cli("remember")
        self.assertEqual(code, 2)
        self.assertIn("没有可写入的文本", err)

    def test_scope_after_subcommand(self):
        # 用户直觉是 ``remember ... --scope x``，必须支持
        self.init()
        code, out, _ = self.run_cli("remember", "部署只在周四。",
                                    "--scope", "a/b/c")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("claims", "--scope", "a/b/c")
        self.assertIn("deploy.window", out)

    def test_recall(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("recall", "部署", "--scope", "a/b/c")
        self.assertEqual(code, 0)
        self.assertIn("周四", out)

    def test_recall_empty_message(self):
        self.init()
        code, out, _ = self.run_cli("recall", "没有的东西", "--scope", "a/b/c")
        self.assertEqual(code, 0)
        self.assertIn("没有召回", out)

    def test_recall_json(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("recall", "部署", "--scope", "a/b/c",
                                    "--json")
        data = json.loads(out)
        self.assertIn("items", data)

    def test_claims(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("claims", "--scope", "a/b/c")
        self.assertIn("thursday", out)

    def test_history(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        self.run_cli("remember", "部署改到周二。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("history", "deploy.window",
                                    "--scope", "a/b/c")
        self.assertEqual(code, 0)
        self.assertIn("superseded", out)
        self.assertIn("current", out)

    def test_trace(self):
        self.init()
        code, out, _ = self.run_cli("remember", "部署只在周四。",
                                    "--scope", "a/b/c", "--json")
        atom_id = json.loads(out)["claims"][0].get("atom_id")
        records = self.run_cli("claims", "--scope", "a/b/c", "--atoms",
                               "--json")
        items = json.loads(records[1])
        code, out, _ = self.run_cli("trace", items[0]["atom_id"])
        self.assertEqual(code, 0)
        self.assertIn("atom", out)

    def test_forget_requires_reason(self):
        self.init()
        with self.assertRaises(SystemExit):
            main(["forget", "at_x", "--config", self.cfg])

    def test_gc_dry_run(self):
        self.init()
        self.run_cli("remember", "旧记录。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("gc", "--scope", "a/b/c")
        self.assertEqual(code, 0)
        self.assertIn("预演", out)

    def test_stats(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("stats")
        self.assertEqual(code, 0)
        self.assertIn("记忆条数", out)

    def test_doctor(self):
        self.init()
        code, out, _ = self.run_cli("doctor")
        self.assertEqual(code, 0)
        self.assertIn("通过", out)

    def test_ledger_verify(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("ledger", "verify")
        self.assertEqual(code, 0)
        self.assertIn("账本完整", out)

    def test_ledger_replay_dry(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("ledger", "replay")
        self.assertEqual(code, 0)
        self.assertIn("预演", out)

    def test_ledger_anchor(self):
        self.init()
        self.run_cli("remember", "部署只在周四。", "--scope", "a/b/c")
        code, out, _ = self.run_cli("ledger", "anchor")
        self.assertEqual(code, 0)
        self.assertIn("head=", out)

    def test_session_checkpoint(self):
        self.init()
        code, out, _ = self.run_cli("session", "checkpoint", "--id", "s1",
                                    "--goal", "修 bug", "--done", "定位",
                                    "--scope", "a/b/c")
        self.assertEqual(code, 0)
        self.assertIn("对齐", out)

    def test_version(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
