"""最小 HTTP 接口。

只用标准库 ``http.server``。理由和整个项目一致：零依赖。

三个必须处理好的地方（都踩过）：

1. **请求体长度**：``rfile.read(n)`` 必须按 ``Content-Length`` 读，
   ``read()`` 无参在 keep-alive 连接上会阻塞到超时
2. **错误也要返回 JSON**：返回 HTML 错误页会让客户端解析失败，
   然后报一个与真实原因无关的解析错误
3. **写清 CORS**：浏览器直连时预检失败，前端只看到网络错误

不是生产级 web 服务器（没有 worker 池、没有超时管理），
定位是**单机本地服务**。真要上生产就套 nginx 并且只监听 127.0.0.1。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple

from ..bridges.surface import call_tool, describe_tools


def make_handler(engine: Any) -> type:
    class Handler(BaseHTTPRequestHandler):
        server_version = "memlane/1.0"
        protocol_version = "HTTP/1.1"

        # -- 工具方法 -------------------------------------------------
        def _send(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers",
                             "Content-Type, Authorization")
            self.send_header("Access-Control-Allow-Methods",
                             "GET, POST, OPTIONS")
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> Optional[Dict[str, Any]]:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0:
                return {}
            raw = self.rfile.read(n)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                self._send(400, {"ok": False, "error": "请求体不是合法 JSON：%s"
                                 % exc})
                return None
            return data if isinstance(data, dict) else {"value": data}

        # -- 路由 -----------------------------------------------------
        def do_OPTIONS(self) -> None:           # noqa: N802
            self._send(204, {})

        def do_GET(self) -> None:               # noqa: N802
            if self.path in ("/health", "/healthz"):
                st = engine.stats()
                self._send(200, {"ok": True, "version": "1.0.0",
                                 "atoms": st["atoms"],
                                 "claims": st["claims"],
                                 "seq_head": st["seq_head"]})
                return
            if self.path == "/tools":
                self._send(200, {"ok": True, "tools": describe_tools()})
                return
            self._send(404, {"ok": False, "error": "未找到 %s" % self.path})

        def do_POST(self) -> None:              # noqa: N802
            payload = self._body()
            if payload is None:
                return
            path = self.path.rstrip("/")
            if path.startswith("/call"):
                name = payload.pop("tool", "") or payload.pop("name", "")
                if not name:
                    self._send(400, {"ok": False, "error": "缺少 tool 字段"})
                    return
                args = payload.pop("arguments", payload)
                self._send(200, call_tool(engine, name, args or {}))
                return
            alias = {
                "/recall": "memory_recall",
                "/remember": "memory_remember",
                "/claims": "memory_claims",
                "/history": "memory_history",
                "/trace": "memory_trace",
            }
            if path in alias:
                self._send(200, call_tool(engine, alias[path], payload))
                return
            self._send(404, {"ok": False, "error": "未找到 %s" % self.path})

        def log_message(self, fmt: str, *a: Any) -> None:
            # 默认实现把每条请求打到 stderr，会淹没真实日志
            return
    return Handler


def serve(engine: Any, host: str = "127.0.0.1", port: int = 8787,
          block: bool = True) -> Tuple[ThreadingHTTPServer, threading.Thread]:
    """启动服务。返回 (server, thread)，便于测试里 shutdown。"""
    httpd = ThreadingHTTPServer((host, port), make_handler(engine))
    httpd.daemon_threads = True
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    if block:
        try:
            th.join()
        except KeyboardInterrupt:
            httpd.shutdown()
    return httpd, th
