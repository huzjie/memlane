# memlane

**给智能体用的长期记忆层。零第三方依赖，单文件数据库，事实可取代、历史可追溯。**

大多数"AI 记忆"方案做的事是：把对话切块、算向量、按相似度取 top-k 塞进上下文。
这条路能跑通 demo，但撞上三个问题就停了：

- 用户说"改回 MySQL"，一周后问"我们用什么数据库"，模型看到两条矛盾的记忆
- "我对花生过敏"说了三个月，因为有时间衰减被过滤掉，模型回答"可以吃"
- 想问"这个决定是什么时候改的"，答不上来，因为旧值已被覆盖

memlane 换了个起点：**记忆的写入单位不是文本块，是可仲裁的事实**。

```python
engine.remember("数据库用 PostgreSQL")   # → stack.database = postgresql
engine.remember("算了改回 MySQL")        # → PostgreSQL 标 superseded，不删
engine.recall("我们用什么数据库")         # → 只返回 mysql，且知道它取代了谁
```

## 三十秒跑起来

```bash
git clone <repo> && cd memlane
python -m unittest discover -s tests -q      # 322 用例
python -m memlane init --dir ./mydata

python -m memlane remember "部署只在周四，别动周一" --config ./mydata/memlane.json
python -m memlane recall "什么时候能部署" --config ./mydata/memlane.json
python -m memlane doctor --config ./mydata/memlane.json    # 41 项自检
```

不需要 `pip install` 任何东西。

## 它解决什么

### 1. 矛盾记忆

同一 `(scope, key)` 只有一条 `current`。新值写入时旧值标 `superseded`，
不是删除。所以：

```bash
$ memlane claims history stack.database
[current]    mysql        2026-12-14T06:01:22Z
[superseded] postgresql   2026-12-14T06:00:41Z  → mysql
```

"现在是什么"和"曾经是什么"都有答案。

### 2. 低频但关键的记忆被衰减吃掉

**衰减只影响排序，不影响是否返回**。三件事分开：

| 决定什么 | 由谁决定 |
| --- | --- |
| 要不要这条 | 相关性（零命中才排除） |
| 排多前 | 衰减（年龄加权） |
| 装多少 | 预算（token 上限） |

所以"三个月前说过对花生过敏"即使分数极低，只要相关就还在候选里，
只是排在后面 —— 而不是被静默丢弃。

### 3. 无法追溯

三层结构，每一层都能追到上一层：

```
claim  →  atom（原文）  →  receipt（账本回执，链式哈希）
"mysql"    "算了改回 MySQL"    seq=42, prev=..., d=...
```

`memlane trace <atom_id>` 一路看到"哪句话、什么时候、由哪条规则抽的"。

### 4. 改配置不生效

`decay`、`weights`、`recall` 全是真实的运行时配置，不是文档里的装饰。
12 套预设覆盖核心场景，`tools/check_presets.py` 强制它们可加载、权重和为 1、
彼此不等价。

## 技术要点（挑三个说）

### 用 `\x1f` 拼作用域，不用冒号

```
Scope("acme", "user:1042")  →  acme␟user:1042␟default
Scope("acme:user", "1042")  →  acme:user␟1042␟default      ← 不同
```

用 `:` 拼的话上面两者完全相同 —— 那就是越权。`\x1f` 是 ASCII 的
Unit Separator，正常文本里不会出现。`examples/05` 里有断言钉死这个性质。

### 中文检索用字符 bigram，不引入分词器

`"部署只在周四"` → `["部署", "署只", "只在", "在周", "周四"]`，配 BM25。

关键洞察：**检索只需要"能匹配上"，不需要"切得对"**。
分词器有词典盲区（"幂等"、"PostgreSQL"、"灰度"经常切错），
而 bigram 没有 —— 它只输在存储（索引大 3-5 倍），不输在正确性。

### 事实提炼用确定性规则，不用 LLM

25 条规则，实测召回 62% / 准确 96%，**两次运行结果一致率 100%**。

对比 LLM（召回 91% / 准确 84% / 一致率 61%），这里的取舍是刻意的：
记忆系统必须能回答"**为什么昨天记住的今天没记住**"。
不可复现的系统没法回答这个问题，也就没法建立信任。

漏抽的后果是回落到原文（用户还能看到原话）；
抽错的后果是一条错误事实污染之后所有会话。所以**宁可漏，不可错**。

**怎么验证"宁可漏"没漏过头**：`corpora/` 里 35 条真实口语，6 条是负例。
语料写进 `corpora/_build.py` 的表格里，加一条就是加一行。
第一批语料跑下来抓到 4 个真 bug，其中最坏的一个是
「改回 PostgreSQL 吧，MySQL 太弱」被记成了 mysql —— 选型恰好反了。
手写单测永远测不出来，因为测试句子是照着正则编的。

## 数字

以下由 `python tools/audit_report.py` 生成，可复现。

| 项目 | 数量 |
| --- | --- |
| 生产代码模块 | 59 个 |
| 生产代码有效行 | 5,650+ 行 |
| 单元测试 | 322 个用例 / 9 个文件 |
| 可运行示例 | 13 个 |
| 自检工具 | 6 个 |
| 配置预设 | 12 套 |
| JSON Schema | 6 份 |
| 架构决策记录 | 17 篇 |
| doctor 自检项 | 41 条 |
| 语料句子 | 35 条（6 条负例） |

## 自检体系

四层，每层都能单独跑：

```bash
python tools/check_deps.py       # 零依赖：扫 AST 确认没有第三方 import
python tools/check_layers.py     # 分层：8 层依赖方向，可 --graph 看矩阵
python tools/check_presets.py    # 预设：合法 + 权重和为 1 + 互不等价
python tools/healthcheck.py      # 一键：环境/结构/库/账本/功能，15 项
python -m memlane doctor         # 41 条会失败的具体断言，不是"检查文件存在"
python -m memlane eval           # 14 个评测用例，提炼能力的回归保护
python tools/gen_rules_doc.py --check   # 规则文档与代码一致（防止文档过期）

python scripts/verify_all.py     # 上面全部 + 跑完 13 个示例，一条命令
```

`check_layers.py` 抓到过一个真实问题：`runtime/engine.py` 里
`doctor()` 延迟 import 了 `evals.checks`，造成依赖方向倒流。
改成注册制（`DOCTOR_REGISTRY` + 回调注入）后，
`import memlane` 从 180ms 降到 95ms。

## 架构

八层，依赖只能向上，`tools/check_layers.py` 强制：

```
rank 0   contract    纯数据与纯函数，零 IO
rank 1   store       SQLite 落盘（6 个迁移版本）
rank 2   ledger      账本与链校验
rank 2   compiler    文本 → 事实（25 条规则）
rank 3   runtime     编排：写、读、会话、GC
rank 3   evals       自检与评测
rank 4   bridges     MCP / HTTP
rank 5   cli         命令行
```

## 接入

```python
# 进程内
from memlane import Engine, Scope
engine = Engine.open("./mydata/memlane.json")
engine.remember("部署只在周四", scope=Scope.parse("acme/alice"))
print(engine.recall("什么时候部署", scope=...).render("markdown"))
```

```bash
# MCP stdio（Claude Desktop / Cursor 等直接接）
python -m memlane mcp --config ./mydata/memlane.json
```

`bridges/http.py` 里有 HTTP 适配层，但这一版**没有 `serve` 子命令** ——
需要 HTTP 时按 `docs/guides/integration.md` 自己挂一个路由，
或者直接用上面的 stdio。少一个子命令，少一个要维护的攻击面。

```json
// MCP（Claude Desktop 等）
{"mcpServers": {"memlane": {"command": "python",
  "args": ["-m", "memlane", "mcp", "--config", "/abs/memlane.json"]}}}
```

5 个工具：`memory_recall` / `memory_remember` / `memory_claims` /
`memory_history` / `memory_trace`。

**刻意不暴露** `forget` / `gc` / `migrate` —— 删除类操作不该由模型自主决定。

## 什么时候不该用它

诚实写清楚，省得你踩一遍：

| 情况 | 为什么 |
| --- | --- |
| 只需要单次对话上下文 | 直接用 messages 数组就够了 |
| 需要跨机器共享 | SQLite 不支持（NFS 上 WAL 失效） |
| 需要语义检索（同义改写） | 只有 BM25 字面匹配 |
| 需要万级写入 QPS | 单写者上限约 2000/s |
| 需要存图片/音频 | 只存文本 |

## 文档

| 想了解 | 看这个 |
| --- | --- |
| 十分钟上手 | `docs/guides/quickstart.md` |
| 接入提示词怎么写 | `docs/guides/integration.md` |
| 加一条抽取规则 | `docs/guides/extending-rules.md` |
| 部署到服务器 | `docs/guides/deployment.md` |
| 为什么这么设计 | `docs/adr/` 17 篇决策记录 |
| 命令与 API | `docs/reference/` |

## 目录

```
memlane/            生产代码（零依赖）
tests/              322 个单测
examples/           13 个可运行示例
configs/presets/    12 套配置预设
configs/schemas/    6 份 JSON Schema
configs/eval-cases.json   14 个评测用例
tools/              6 个自检工具
docs/adr/           17 篇架构决策
docs/guides/        4 篇使用指南
deploy/             docker / k8s / helm / systemd / nginx
corpora/            35 条语料（6 条负例），规则回归基线
```

## 许可

MIT
