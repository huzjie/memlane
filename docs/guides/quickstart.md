# 十分钟上手

从零到一个能用的记忆层。全部命令可直接复制。

## 0. 前提

- Python 3.9+
- 不需要装任何第三方包

```bash
git clone <repo> && cd memlane
python -m unittest discover -s tests -q   # 应该 291 个用例全过
```

## 1. 初始化

```bash
python -m memlane init --dir ./mydata --tenant acme
```

输出：

```
✅ 已初始化：/abs/path/mydata
   配置 /abs/path/mydata/memlane.json
   库   /abs/path/mydata/data/memlane.db（schema v6）
   账本 /abs/path/mydata/data/journal.jsonl
```

三个文件的作用：

| 文件 | 作用 | 能不能删 |
| --- | --- | --- |
| `memlane.json` | 配置 | 不能，删了要用默认值 |
| `data/memlane.db` | 当前状态 | 不能，删了记忆全丢 |
| `data/journal.jsonl` | 变更历史 | 不能，删了没法审计 |

**备份就备份整个目录。** 三个文件是一体的。

## 2. 记住一件事

```bash
python -m memlane remember "数据库用 PostgreSQL，端口 5432" \
    --config ./mydata/memlane.json \
    --scope acme/alice
```

输出：

```
已记忆 1 条
  原子 at_4cf94c7ef37b7dc7
  抽出 2 条事实
    stack.database = postgresql  (rule=stack.db)
    config.port    = 5432        (rule=fact.port)
```

注意"抽出 2 条事实"这部分 —— 你没有告诉它要抽成什么，
它自己从中文里读出了两个键值对。

## 3. 问它记不记得

```bash
python -m memlane recall "我们数据库用的什么" \
    --config ./mydata/memlane.json \
    --scope acme/alice
```

输出（markdown 格式，可直接拼进提示词）：

```markdown
## 相关事实

- **stack.database**: postgresql
- **config.port**: 5432

## 相关记录

- 2026-12-14: 数据库用 PostgreSQL，端口 5432
```

## 4. 改口，看历史

```bash
python -m memlane remember "算了，还是换回 MySQL 吧" \
    --config ./mydata/memlane.json --scope acme/alice

python -m memlane claims history stack.database \
    --config ./mydata/memlane.json --scope acme/alice
```

输出：

```
stack.database 的历史（2 代）
  [current]    mysql       2026-12-14T06:01:22Z
  [superseded] postgresql  2026-12-14T06:00:41Z  → mysql
```

**关键点：`postgresql` 没有被删掉，只是不再是 current。**
所以你现在问"数据库用什么"会得到 MySQL，
但问"我们之前用什么"还能答出来。

## 5. 看一条记忆的完整来路

```bash
python -m memlane claims  --config ./mydata/memlane.json --scope acme/alice
```

```
current 事实（2 条）
  config.port      = 5432        conf=0.80  from=at_4cf94c7e
  stack.database   = mysql       conf=0.86  from=at_9a2f11c3
```

`from` 指向原子 id。想看原文：

```bash
python -m memlane trace at_4cf94c7ef37b7dc7 \
    --config ./mydata/memlane.json
```

这条链路是完整的：**claim → atom → 账本回执**。
任何一条事实都能追到"哪句话、什么时候、因为什么"。

## 6. 自检

```bash
python -m memlane doctor --config ./mydata/memlane.json
```

```
契约：canonical_json 稳定                       PASS
契约：stable_hash 与 PYTHONHASHSEED 无关        PASS
...
账本：链校验通过                                PASS
账本：序号无断裂                                PASS
GC：默认预演不删除任何数据                       PASS

41/41 通过
```

41 条都是**会失败的具体条件**，不是"检查文件存在"。
任何一条红了，说明功能真的坏了。

## 7. 接入大模型（任选一种）

### 方式 A：CLI（最简单）

```python
import subprocess, json

def get_context(question, scope="acme/alice"):
    out = subprocess.run(
        ["python", "-m", "memlane", "recall", question,
         "--config", "./mydata/memlane.json",
         "--scope", scope, "--json"],
        capture_output=True, text=True, check=True)
    return json.loads(out.stdout)["text"]
```

### 方式 B：HTTP

```bash
python -m memlane serve --config ./mydata/memlane.json --port 8765
```

```bash
curl -s localhost:8765/call \
  -H 'Content-Type: application/json' \
  -d '{"tool":"memory_recall","args":{"query":"数据库","budget_tokens":600}}'
```

### 方式 C：MCP（模型自己决定调）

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

三个方式暴露的是同一套工具：
`memory_recall` / `memory_remember` / `memory_claims` /
`memory_history` / `memory_trace`。

## 8. 挑一套预设

12 套预设覆盖常见场景，直接抄：

```bash
cp configs/presets/coding_agent.json ./mydata/preset.json
# 看内容，把需要合并的字段手工并进 memlane.json
```

| 预设 | 适合 |
| --- | --- |
| `balanced` | 通用对话助手（默认） |
| `coding_agent` | 编码助手：预算紧、事实优先 |
| `long_horizon` | 长期陪伴：半衰期一个季度 |
| `support_desk` | 客服工单：短半衰期、强 GC |
| `research_notes` | 研究笔记：大预算、几乎不衰减 |
| `pinned_prefs` | 只存用户偏好，永不衰减 |
| `strict_audit` | 金融医疗：强制幂等键、GC 永久预演 |
| `multi_tenant` | 多租户 SaaS |
| `edge_offline` | 端侧设备：最小预算 |
| `batch_pipeline` | 离线批量导入 |
| `warm_handoff` | 交接班：结论优先 |
| `local_dev` | 开发调试：最吵的日志 |

## 9. 常见的三个坑

### 坑 1：忘了加 `--scope`

不加就用配置里的默认（`default/default/default`）。
单机单用户没问题，多用户时一定记住加。

### 坑 2：以为 `recall` 会返回所有相关记忆

不会。它受 `budget_tokens` 限制，装不下的进 `dropped`。
用 `--json` 能看到被挤掉了什么。

### 坑 3：改了配置文件但没生效

配置文件在**每次命令启动时读取**，不是常驻进程。
所以改完直接跑下一条命令就生效了 —— 除非你用了 `serve`
或 `mcp`，那两个是常驻的，要重启。

## 10. 下一步

- 想看设计取舍 → `docs/adr/`，15 篇决策记录
- 想看完整示例 → `examples/`，13 个可运行脚本
- 想接入自己的系统 → `docs/guides/integration.md`
- 想部署到服务器 → `docs/guides/deployment.md`
- 想改规则表 → `docs/guides/extending-rules.md`
