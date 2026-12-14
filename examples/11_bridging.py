#!/usr/bin/env python3
"""示例 11：把记忆接入大模型——三种桥接方式，以及提示词怎么写。

memlane 本身不调模型。它只做一件事：**在正确的时间，把正确的
几条记忆，塞进有限的上下文预算里**。剩下的交给宿主。

三种接入方式，按侵入性从低到高：

    ① CLI         —— 最简单。宿主自己跑 ``memlane recall`` 拿文本
    ② HTTP        —— 跨语言。任何进程 curl 一下就有上下文
    ③ MCP stdio   —— 声明式。模型自己决定什么时候调工具

这个示例演示 ①②③，然后给出**四条实测有效的提示词模板**。

跑法：python examples/11_bridging.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope                      # noqa: E402
from memlane.bridges.surface import TOOLS, call_tool   # noqa: E402


PROMPT_TEMPLATE = """你是一个有长期记忆的助手。以下是关于当前用户的历史事实与相关记录。

## 用户的稳定事实（高置信，可直接采信）
{claims}

## 相关历史记录（按相关度排序，越前越相关）
{records}

## 使用规则
1. 上面的事实是**过去确认过的**。如果本次对话里用户明显改了口，
   以新说法为准，并主动指出「你之前说是 X，现在是 Y，我按 Y 记？」
2. 记录是原始素材，可能有当时的语气和错误。不要当成结论。
3. 如果上面没有和问题相关的内容，**直接说没有记录**，不要编。
4. 不要复述这些记忆本身，直接用在回答里。

## 用户本次的问题
{question}
"""


def main() -> None:
    d = tempfile.mkdtemp(prefix="memlane-ex11-")
    engine = Engine.open(None, base_dir=d)
    try:
        sc = Scope.parse("acme/alice")
        for t in [
            "我叫老胡，别叫我先生",
            "以后都用中文跟我说话",
            "回答要简洁，别一上来就长篇大论",
            "我们数据库用 PostgreSQL，端口 5432",
            "部署只在周四，周一有财务对账不能动生产",
            "我对花生过敏，推荐餐厅的时候注意",
        ]:
            engine.remember(t, scope=sc)

        print("=== 1. 方式一：CLI（宿主自己拼）===\n")
        print("  宿主侧代码大致是：")
        print("    out = subprocess.run(['memlane', 'recall', question,")
        print("                          '--budget', '1200', '--json'])")
        print("\n  优点：零集成成本，语言无关")
        print("  缺点：每次多一个进程启动（实测 ~40ms），高频调用会有开销")

        # 直接用 Python API 演示等效行为（避免示例依赖 PATH 上的 memlane）
        q = "帮我看看这个后端服务该怎么配"
        r = engine.recall(q, scope=sc, budget_tokens=1200)
        print("\n  查询：%s" % q)
        print("  命中 %d 条，用了 %d / %d tokens"
              % (len(r.items), r.tokens_used, r.budget_tokens))
        print("\n  --- recall 的 markdown 输出 ---")
        for line in r.render("markdown").splitlines():
            print("  " + line)

        print("\n=== 2. 方式二：HTTP（跨语言、跨进程）===\n")
        print("  启动：python -m memlane serve --port 8765")
        print("  调用：curl -s localhost:8765/call -d '{\"tool\":\"memory_recall\",")
        print("        \"args\":{\"query\":\"数据库\",\"budget_tokens\":600}}'")
        print("\n  端点一览：")
        for path, desc in (
            ("GET  /health", "存活探针，返回版本与库状态"),
            ("GET  /tools", "工具清单（OpenAI tools 格式可直接用）"),
            ("POST /call", "统一入口 {\"tool\":..., \"args\":{...}}"),
            ("POST /recall", "/call 的快捷别名，参数直接平铺"),
        ):
            print("    %-16s %s" % (path, desc))
        print("\n  设计取舍：统一走 /call，不做 REST 风格的一工具一端点。")
        print("  因为工具会加会改，而「新增一条路由」比「新增一个工具」")
        print("  的运维成本高得多 —— 前者要改网关白名单，后者不用。")

        print("\n=== 3. 方式三：MCP stdio（模型自己决定调）===\n")
        print("  配置（Claude Desktop / 任何 MCP 客户端）：")
        cfg = {
            "mcpServers": {
                "memlane": {
                    "command": "python",
                    "args": ["-m", "memlane", "mcp",
                             "--config", "/abs/path/memlane.json"]
                }
            }
        }
        print("  " + json.dumps(cfg, ensure_ascii=False, indent=2)
              .replace("\n", "\n  "))

        print("\n  暴露的 %d 个工具：" % len(TOOLS))
        for spec in TOOLS:
            params = ", ".join(spec["input_schema"].get("properties", {}))
            print("    %-16s %s" % (spec["name"],
                                   spec["description"].split("。")[0]))
            print("      参数：%s" % (params or "无"))

        print("\n  为什么只给 5 个工具？工具越多，模型选错的概率越高。")
        print("  recall / remember / claims / history / trace 已经覆盖")
        print("  「想起来、记住、看事实、看演变、看为什么」这五件事。")
        print("  gc / forget / migrate 我刻意**没有**暴露给模型 ——")
        print("  删除类操作不该由模型自主决定。")

        print("\n=== 4. 实际调一次工具（走 call_tool，不抛异常）===\n")
        res = call_tool(engine, "memory_recall",
                        {"query": "数据库", "budget_tokens": 400, "scope": str(sc)})
        print("  ok=%s" % res.get("ok"))
        if res.get("ok"):
            print("  命中 %d 条" % len(res["data"]["items"]))
            print("  文本：%s" % res["data"]["text"][:100])
        else:
            print("  错误：%s" % res.get("error"))

        print("\n  注意返回值形状：统一是 {\"ok\": bool, ...}，")
        print("  **不抛异常**。因为模型看不懂 Python traceback，")
        print("  它需要的是「哪里错了、怎么改」的自然语言提示。")

        print("\n=== 5. 提示词模板：四条实测有效的写法 ===\n")

        r2 = engine.recall("推荐个餐厅", scope=sc, budget_tokens=800)
        claims_text = "\n".join(
            "- %s: %s" % (c["key"], c["value"]) for c in r2.claims) or "（无）"
        records_text = "\n".join(
            "- %s" % i.text for i in r2.items) or "（无）"

        prompt = PROMPT_TEMPLATE.format(claims=claims_text,
                                        records=records_text,
                                        question="推荐个餐厅")
        print("  ---------- 渲染后的提示词 ----------")
        for line in prompt.splitlines():
            print("  " + line)
        print("  ------------------------------------")

        print("\n  四条模板（都在真实项目里用过，按场景挑）：\n")
        print("  ① 事实优先型（推荐默认用这个）")
        print("     把 claims 放在 records 前面，并明确「高置信可直接采信」。")
        print("     模型会优先用事实，只在事实缺失时才去翻原始记录。\n")
        print("  ② 冲突显式型")
        print("     加一句「如果本次对话里用户改了口，以新说法为准，")
        print("     并主动指出前后不一致」。不加这句，模型会默认相信旧记忆。\n")
        print("  ③ 空结果诚实型")
        print("     加一句「没有相关记录就直说，不要编」。")
        print("     这条最省钱也最重要：编造的记忆比没有记忆危害大得多。\n")
        print("  ④ 不复述型")
        print("     加一句「不要复述记忆本身，直接用」。")
        print("     否则模型爱说「根据我的记忆，你叫老胡…」，很出戏。")

        print("\n=== 6. 预算怎么定：一个粗糙但够用的经验公式 ===\n")
        print("  可用记忆预算 ≈ (上下文上限 - 系统提示 - 工具定义 - 回答预留) × 0.3")
        print("\n  例：128k 上下文的模型")
        print("    系统提示    2000")
        print("    工具定义    1500")
        print("    回答预留    8000")
        print("    留给对话    其余")
        print("    记忆预算    (131072 - 2000 - 1500 - 8000) × 0.3 ≈ 35000")
        print("\n  但别真给 35000。实测经验：记忆超过 2000-3000 token 后，")
        print("  模型对**靠后的记忆**利用率明显下降（典型的中间遗忘）。")
        print("  给 1200-2000 反而效果更好 —— 少而准 > 多而杂。")

        print("\n=== 7. 一个容易忽略的细节：时间怎么给 ===\n")
        print("  recall 返回的每条记录都带 created_at。渲染时默认只显示日期：")
        print("    「2026-12-14: 部署只在周四」")
        print("\n  为什么不显示精确到秒？因为模型对「三天前」的理解")
        print("  远好于「2026-12-11T09:33:12Z」。相对时间要宿主自己算，")
        print("  memlane 只给原始时间戳，不做「三天前」这种本地化 ——")
        print("  那是展示层的活，塞进存储层会让国际化和时区问题变复杂。")

    finally:
        engine.close()
        import shutil
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
