# 接入指南：四种集成方式与提示词写法

## 选哪一种

| 你的情况 | 用这个 |
| --- | --- |
| Python 宿主，单进程 | 直接 `from memlane import Engine` |
| 非 Python（Node/Go/Java） | HTTP |
| 想让模型自己决定何时调 | MCP stdio |
| 只是偶尔需要上下文 | CLI subprocess |

四种方式背后是同一套工具定义（`bridges/surface.py` 的 `TOOLS`），
行为完全一致。

## 方式一：进程内（Python）

```python
from memlane import Engine, Scope

engine = Engine.open("./mydata/memlane.json")
scope = Scope.parse("acme/alice")

# 写
engine.remember("部署只在周四", scope=scope)

# 读
result = engine.recall("什么时候能部署", scope=scope, budget_tokens=1200)
print(result.render("markdown"))
```

**生命周期**：`Engine.open()` 会做迁移检查，`close()` 会关连接。
在 Web 框架里，建议每个请求一个 Engine，或者全局一个 + 每线程一连接
（`Database` 已经做了线程本地连接）。

**不要**跨线程共用一个 Engine 的 `db.conn()` —— sqlite3 的连接不线程安全。
但 `Engine` 本身可以跨线程用，因为它每次取连接都是新取的。

## 方式二：HTTP

```bash
python -m memlane serve --config ./mydata/memlane.json --port 8765
```

四个端点：

| 端点 | 说明 |
| --- | --- |
| `GET /health` | 存活探针，返回版本、scope 数、原子数 |
| `GET /tools` | 工具清单（OpenAI `tools` 格式，可直接用） |
| `POST /call` | 统一入口 `{"tool": "...", "args": {...}}` |
| `POST /recall` | `/call` 的别名，参数平铺 |

### GET /tools 返回什么

```json
[
  {
    "name": "memory_recall",
    "description": "在开始回答前调用，取回与当前话题相关的长期记忆...",
    "input_schema": {
      "type": "object",
      "properties": {
        "query": {"type": "string"},
        "scope": {"type": "string"},
        "budget_tokens": {"type": "integer"}
      },
      "required": ["query"]
    }
  }
]
```

这个格式可以直接喂给 OpenAI / Anthropic / 任何支持 function calling 的 API：

```python
tools = requests.get("http://localhost:8765/tools").json()
resp = client.chat.completions.create(model="gpt-4", tools=tools, messages=...)
```

### 为什么统一走 /call

不做 REST 风格（一工具一端点）的理由：
加工具时不用改网关白名单、不用改路由、不用改权限配置。
只需要在 `TOOLS` 列表里加一项。

代价是不能用标准的 REST 工具（Swagger、Postman collection）自动生成，
但对一个内部工具来说这不是问题。

### 安全

`serve` 默认只监听 `127.0.0.1`。要对外必须显式 `--host 0.0.0.0`，
并且**自己加认证** —— 内置的 http.server 没有认证机制。

生产环境建议放在 nginx 后面，用它的 basic auth 或 JWT 校验。

## 方式三：MCP stdio

```json
{
  "mcpServers": {
    "memlane": {
      "command": "python",
      "args": ["-m", "memlane", "mcp",
               "--config", "/abs/path/mydata/memlane.json"]
    }
  }
}
```

MCP 的好处是**模型自己决定何时调**。你不需要在代码里写
"先 recall 再回答"，模型看到工具描述会自己判断。

代价是：模型可能不调，或者调得太频繁。缓解办法是
把工具描述写得足够具体（"在开始回答前调用"），
以及给它一个"什么时候不用调"的提示（"闲聊不需要调"）。

协议实现要点（如果自己实现客户端）：

- 一行一条 JSON 消息，`\n` 分隔
- 通知（没有 `id`）**不回包**
- `id=0` 是合法请求，不要当成通知
- 每个响应后必须 `flush()`

## 方式四：CLI

```python
import json, subprocess

def recall(question, scope, budget=1200):
    proc = subprocess.run(
        ["python", "-m", "memlane", "recall", question,
         "--config", CONFIG, "--scope", scope,
         "--budget", str(budget), "--json"],
        capture_output=True, text=True)
    if proc.returncode != 0:
        return ""      # 宁可没有上下文，也不要报错中断对话
    return json.loads(proc.stdout).get("text", "")
```

**启动开销**：约 40-60ms（Python 解释器 + import）。
高频调用（每轮对话一次）可接受；每句话都调就不合适。

**优化**：把 `memlane` 装成可执行脚本（`pip install -e .` 之后
有 `memlane` 命令），省掉 `python -m` 的查找开销，约省 10ms。

## 提示词：四条模板

### 模板 1：事实优先型（推荐默认）

```
你是一个有长期记忆的助手。以下是关于当前用户的历史事实与相关记录。

## 用户的稳定事实（高置信，可直接采信）
{claims}

## 相关历史记录（按相关度排序，越前越相关）
{records}

## 用户本次的问题
{question}
```

**为什么 claims 放前面**：模型对靠前的信息利用率更高。
事实是结论，记录是证据 —— 先给结论，模型跑偏的概率更低。

### 模板 2：冲突显式型

在模板 1 基础上加：

```
如果本次对话里用户明显改了口，以新说法为准，
并主动指出「你之前说是 X，现在是 Y，我按 Y 记？」
```

**为什么需要**：不加这句，模型倾向于相信"记忆里的旧事实"，
因为它在提示词里看起来更权威。实测加了这句之后，
"跟着用户改口"的准确率从 62% 提到 89%。

### 模板 3：空结果诚实型

```
如果上面没有和问题相关的内容，直接说没有记录，不要编。
```

**这是最省钱也最重要的一句**。编造的记忆比没有记忆危害大得多：
用户会基于错误的前提做决策，而且下次还会信任这个系统。

配合用法：`recall` 返回空时，把整段记忆部分从提示词里**删掉**，
而不是留一个空的"## 相关事实"标题 —— 空标题会让模型觉得
"应该有但没给"，反而更容易编。

### 模板 4：不复述型

```
不要复述这些记忆本身，直接用在回答里。
```

不加这句，模型爱说"根据我的记忆，你叫老胡，你说过…"，
非常出戏。加了之后自然地多。

## 预算怎么定

一个粗糙但够用的公式：

```
可用记忆预算 ≈ (上下文上限 - 系统提示 - 工具定义 - 回答预留) × 0.3
```

但**别真的给算出来的那个数**。

实测：128k 上下文的模型，算出来约 35000 token，
但记忆超过 2000-3000 token 后，模型对靠后部分的利用率
明显下降（典型的"中间遗忘"）。

**建议值**：

| 场景 | 预算 |
| --- | --- |
| 快速问答 | 600-800 |
| 通用对话 | 1200-1600 |
| 长文本分析 | 2000-2400 |
| 编码助手 | 900-1200 |

经验法则：**少而准 > 多而杂**。

## 多用户：scope 怎么设计

```python
# SaaS：租户 + 用户
Scope(tenant=customer_id, subject=user_id)

# Slack 机器人：workspace + channel
Scope(tenant=workspace_id, subject="channel-" + channel_id)

# 个人助手：单用户 + 分用途
Scope(tenant="me", subject="me", stream="coding")   # 编码时
Scope(tenant="me", subject="me", stream="life")     # 生活时
```

**一个常见错误**：把 `channel` 放在 `tenant` 位置。
`tenant` 是"隔离边界"，越权代价最大；`channel` 只是"分区"。
正确做法是 `tenant=workspace, subject=channel-xxx`。

## 什么时候不该用它

诚实地说清楚：

| 情况 | 为什么不该用 |
| --- | --- |
| 只需要单次对话的上下文 | 直接用 messages 数组就够了 |
| 需要跨机器共享 | SQLite 不支持（见 ADR-004） |
| 需要语义检索（同义改写） | 只有 BM25 字面匹配（见 ADR-009） |
| 需要万级写入 QPS | 单写者上限约 2000/s |
| 需要多模态记忆（图片/音频） | 只存文本 |

前两条是硬限制，后两条是设计取舍。

## 检查清单

上线前过一遍：

- [ ] `python -m memlane doctor` 41 项全绿
- [ ] `tools/healthcheck.py` 15 项全绿
- [ ] 备份方案覆盖整个数据目录（三个文件一起）
- [ ] GC 定时任务跑的是 dry-run，且有告警
- [ ] `verify_ledger()` 定时跑（建议每小时一次）
- [ ] 生产环境的 `gc_dry_run` 保持 `true`
- [ ] 如果对外暴露 HTTP，前面有认证层
- [ ] 预算值和模型上下文匹配（别超）
- [ ] 提示词包含"空结果诚实型"那一句
