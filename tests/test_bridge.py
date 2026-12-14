"""桥接层测试。

两组契约，都是"不说就会做错"的类型：

* MCP 通知（无 id）**不能回包**，回了算协议错误
* tools/call 的失败要变成 ``isError=true`` 的结果，而不是 JSON-RPC error ——
  否则客户端会当成"服务坏了"去重试，而其实是参数问题
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request

sys.path.insert(0, ".")

from memlane.bridges.mcp_stdio import handle, serve
from memlane.bridges.surface import TOOLS, call_tool, describe_tools
from memlane.runtime import Engine


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="memlane_bridge_")
        self.engine = Engine.open(base_dir=self.tmp)

    def tearDown(self):
        self.engine.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestSurface(BridgeCase):
    def test_tools_have_required_fields(self):
        for t in TOOLS:
            self.assertIn("name", t)
            self.assertIn("description", t)
            self.assertIn("input_schema", t)

    def test_tool_count_is_small(self):
        # 工具表本身就是上下文成本；超过 8 个说明设计跑偏了
        self.assertLessEqual(len(TOOLS), 8)

    def test_unknown_tool(self):
        r = call_tool(self.engine, "nope", {})
        self.assertFalse(r["ok"])
        self.assertIn("hint", r)

    def test_remember_then_recall(self):
        r1 = call_tool(self.engine, "memory_remember",
                       {"text": "部署只在周四。", "scope": "a/b/c"})
        self.assertTrue(r1["ok"])
        r2 = call_tool(self.engine, "memory_recall",
                       {"query": "部署 周四", "scope": "a/b/c"})
        self.assertTrue(r2["ok"])
        self.assertFalse(r2["empty"])

    def test_recall_empty_is_not_error(self):
        r = call_tool(self.engine, "memory_recall",
                      {"query": "完全没记过的东西", "scope": "a/b/c"})
        self.assertTrue(r["ok"])
        self.assertTrue(r["empty"])

    def test_missing_required_arg(self):
        r = call_tool(self.engine, "memory_remember", {})
        self.assertFalse(r["ok"])
        self.assertIn("text", r["error"])

    def test_claims_tool(self):
        call_tool(self.engine, "memory_remember",
                  {"text": "部署只在周四。", "scope": "a/b/c"})
        r = call_tool(self.engine, "memory_claims", {"scope": "a/b/c"})
        self.assertTrue(r["ok"])
        self.assertGreater(r["count"], 0)

    def test_history_tool(self):
        call_tool(self.engine, "memory_remember",
                  {"text": "部署只在周四。", "scope": "a/b/c"})
        r = call_tool(self.engine, "memory_history",
                      {"key": "deploy.window", "scope": "a/b/c"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["count"], 1)

    def test_trace_tool(self):
        r1 = call_tool(self.engine, "memory_remember",
                       {"text": "部署只在周四。", "scope": "a/b/c"})
        atom_id = r1["claims"][0]["key"]   # 只是要个存在的 id 路径
        # 直接从库里拿真实 id
        atoms = self.engine.atoms.list_scope(
            __import__("memlane.contract", fromlist=["Scope"])
            .Scope.parse("a/b/c"), limit=1)
        r = call_tool(self.engine, "memory_trace", {"atom_id": atoms[0].id})
        self.assertTrue(r["ok"])
        self.assertTrue(r["found"])

    def test_describe_tools_stable(self):
        self.assertEqual(describe_tools(), describe_tools())


class TestMCP(BridgeCase):
    def test_initialize(self):
        resp = handle(self.engine, {"jsonrpc": "2.0", "id": 1,
                                    "method": "initialize", "params": {}})
        self.assertEqual(resp["result"]["serverInfo"]["name"], "memlane")
        self.assertIn("tools", resp["result"]["capabilities"])

    def test_notification_no_reply(self):
        # 这是硬约束：给 notifications/* 回包会被客户端判为协议错误
        self.assertIsNone(handle(self.engine, {
            "jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_id_zero_is_request_not_notification(self):
        # id=0 是合法请求；用 ``if not msg_id`` 判断会把它当通知丢掉
        resp = handle(self.engine, {"jsonrpc": "2.0", "id": 0,
                                    "method": "ping"})
        self.assertIsNotNone(resp)
        self.assertEqual(resp["id"], 0)

    def test_tools_list(self):
        resp = handle(self.engine, {"jsonrpc": "2.0", "id": 2,
                                    "method": "tools/list"})
        self.assertTrue(resp["result"]["tools"])

    def test_tools_call_ok(self):
        resp = handle(self.engine, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "memory_remember",
                       "arguments": {"text": "部署只在周四。",
                                     "scope": "a/b/c"}}})
        self.assertFalse(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])

    def test_tools_call_error_marked_isError(self):
        resp = handle(self.engine, {
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "memory_remember", "arguments": {}}})
        self.assertIn("result", resp)           # 不是 JSON-RPC error
        self.assertTrue(resp["result"]["isError"])

    def test_unknown_method(self):
        resp = handle(self.engine, {"jsonrpc": "2.0", "id": 5,
                                    "method": "nope"})
        self.assertEqual(resp["error"]["code"], -32601)

    def test_bad_jsonrpc_version(self):
        resp = handle(self.engine, {"jsonrpc": "1.0", "id": 6,
                                    "method": "ping"})
        self.assertEqual(resp["error"]["code"], -32600)

    def test_arguments_must_be_object(self):
        resp = handle(self.engine, {
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "memory_recall", "arguments": "oops"}})
        self.assertEqual(resp["error"]["code"], -32602)

    def test_serve_loop(self):
        stdin = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"
            + "\n"
            + "garbage\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2,
                          "method": "tools/list"}) + "\n")
        stdout = io.StringIO()
        serve(self.engine, stdin=stdin, stdout=stdout)
        lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)          # ping + 解析错误 + tools/list
        self.assertIn("jsonrpc", json.loads(lines[0]))


class TestHTTP(BridgeCase):
    def setUp(self):
        super().setUp()
        from memlane.bridges.http import serve as http_serve
        self.httpd, self.thread = http_serve(self.engine, port=0, block=False)
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def _get(self, path):
        with urllib.request.urlopen(
                "http://127.0.0.1:%d%s" % (self.port, path), timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def _post(self, path, body):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=data,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_health(self):
        r = self._get("/health")
        self.assertTrue(r["ok"])

    def test_tools(self):
        r = self._get("/tools")
        self.assertTrue(r["tools"])

    def test_post_remember(self):
        r = self._post("/remember", {"text": "部署只在周四。",
                                     "scope": "a/b/c"})
        self.assertTrue(r["ok"])

    def test_post_call(self):
        r = self._post("/call", {"tool": "memory_claims",
                                 "arguments": {"scope": "a/b/c"}})
        self.assertTrue(r["ok"])

    def test_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/nope")
        self.assertEqual(ctx.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
