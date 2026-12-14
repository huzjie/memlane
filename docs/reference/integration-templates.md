# 可直接复用的集成模板

这份文档不讲原理，只给能抄走的东西。四块：系统提示词片段、桥接代码、
配置选择、以及七个真实场景的完整调用序列。

---

## 1. 系统提示词片段

把这段塞进 agent 的 system message。**关键是告诉模型它该主动写什么** ——
大多数 agent 之所以"记不住"，不是没存，是压根没说。

```
你有一个长期记忆层（memlane）。它会跨会话保留用户偏好、技术选型和约束。

【什么时候写】
- 用户表达偏好：「我喜欢简洁的回答」「以后都用中文」
- 用户陈述技术选择：「后端用 PostgreSQL」「Node 那边是 18」
- 用户给出约束：「别在周五发版」「回复不要超过三段」
- 用户纠正你之前的做法：「不对，是周四，不是周二」

【什么时候不写】
- 用户只是在提问（「能不能用 PG？」不是选型）
- 一时一地的数值（「这次用 8080 端口试一下」）
- 你猜的、用户没说的话

【怎么写】
用一句完整的陈述句，不要用缩写，不要带上下文指代。
  ✅ 「部署只能安排在周四」
  ❌ 「改成周四了」（少了对象，下一轮谁也看不懂）
  ❌ 「用户说了部署的事」（没内容）

【读的时候】
recall 返回的每条都带 tier（full/hit/trunc）。trunc 说明预算不够，
该条只给了前缀 —— 需要完整内容时再单独查，不要凭前缀猜。
```

### 为什么要写完整的陈述句

规则表按句子抽，而句子里的指代不会跨轮消解。「改成周四了」抽不出
`deploy.window`，因为规则要求句子里出现部署相关词。这不是规则表偷懒，
而是**保存一条无法独立理解的记忆，将来也读不懂**。

### 一个反直觉的建议

让模型**先 recall 再回答**，而不是先回答再 salvage。原因是 recall 会返回
当前生效的 claim（旧值已被 `superseded`），而事后补救往往拿到的是一段
历史对话，里面旧值新值混在一起，模型会挑错那个。

---

## 2. 桥接：把 recall 结果变成提示词

```python
from memlane import Engine, Scope
from memlane.bridges import to_prompt_block

engine = Engine.open("data/memlane.db", journal="data/journal.jsonl",
                     preset="coding_agent")
scope = Scope("acme", "alice", "chat")

result = engine.recall("准备部署", scope=scope, budget_tokens=600)
messages = [
    {"role": "system", "content": "你是助手。\n\n" + to_prompt_block(result)},
    {"role": "user", "content": user_text},
]
```

`to_prompt_block` 的输出长这样：

```
【已知的用户偏好与技术选型】（预算 600 tokens，实用 412）
- 部署窗口：thursday
- 数据库：postgresql（上一版 mysql）
- 语言：zh
- 禁止：friday 发版
```

三条设计约束：

1. **永远标预算**。模型知道自己拿到的不是全部，就不会把"没提到"当作"不存在"。
2. **superseded 用括号标出**，但不省略。旧值常常是有用的上下文 ——
   用户说"改回 PostgreSQL"时，知道之前是 MySQL 才能理解"改回"。
3. **禁止项单独成行**。和正向偏好混在一起时，模型倾向于只看正向的。

### 手动拼装（不想依赖 bridges 时）

```python
lines = ["【你的记忆】"]
for item in engine.recall("", scope=scope, budget_tokens=400).items:
    lines.append("- %s：%s" % (item.key, item.value))
prompt = "\n".join(lines)
```

空 query 返回按衰减排序的当前 claim —— 适合当作每轮固定的背景注入。

---

## 3. 配置怎么选

十二套预设，按场景对号入座。选错了不会崩，只是行为不对：

| 场景 | 预设 | 为什么 |
| --- | --- | --- |
| 编码助手，跨会话记项目约定 | `coding_agent` | 偏好权重高、预算中等、严格去重 |
| 客服 / 工单 | `support_desk` | 短期权重高，避免把三个月前的抱怨当现状 |
| 批处理流水线，写一次读多次 | `batch_pipeline` | 写入批量提交、召回预算大 |
| 边缘设备 / 离线 | `edge_offline` | 小缓存、无并发假设、关闭索引重建 |
| 本地开发调试 | `local_dev` | 详细日志、放宽校验 |
| 长期陪伴 / 个人助理 | `long_horizon` | 慢衰减、偏好不衰减 |
| 多租户 SaaS | `multi_tenant` | 严格 scope 校验、按 tenant 隔离配额 |
| 钉死的偏好（红线） | `pinned_prefs` | `decay.kind = none`，永不因时间降权 |
| 研究笔记 | `research_notes` | 大预算、不衰减、允许大量 supersede |
| 审计 / 合规 | `strict_audit` | 保留所有 atom、GC 关闭、每条写都留 receipt |
| 会话交接 | `warm_handoff` | 侧重最近若干轮、压缩旧值 |
| 均衡（默认） | `balanced` | 什么都不是很极端 |

### 最常见的两个配置错误

**把 `half_life_seconds` 写成 0。** `kind` 为 `none` 时半衰期用不上，
但构造仍要求正数。写 0 会在加载时报错，看起来像别的问题。
用 `31536000`（一年）。

**只在预设里改 decay，然后奇怪为什么没生效。** 衰减值的三级优先是
`atom.meta.decay` → `config.decay` → 默认 30 天指数。如果配置里没这个字段
就永远不会被读到 —— 这个"配置静默失效"的 bug 真实存在过，
改了半天没有任何反应也不报错。`tests/test_runtime.py::TestDecayWiring`
就是为了钉死它。

---

## 4. 七个场景的完整序列

### 4.1 记住一句话，下一轮能查到

```python
engine.remember("以后都用中文跟我说话", scope=scope)
hit = engine.recall("回复语言", scope=scope)
# hit.items[0].key == "pref.language.code", value == "zh"
```

### 4.2 改口：后说的取代先说的

```python
engine.remember("部署安排在周三", scope=scope)
engine.remember("不对，改到周四", scope=scope)

r = engine.recall("部署", scope=scope)
# 当前：deploy.window = thursday
# 历史：deploy.window = wednesday (superseded)

r2 = engine.recall("部署", scope=scope, include_superseded=True)
# 两条都在，当前那条 score 更高
```

**注意**：第二条必须是能独立理解的句子。写"改到周四"可以（规则表认得
光杆改口），写"就那个改一下"不行。

### 4.3 否定：别用什么

```python
engine.remember("不要用 SQLite 存生产数据", scope=scope)
# 落到 stack.avoid.database = sqlite，不是 stack.database
```

为什么分开存：如果写进同一个 key，一句"不要用 Oracle"会取代掉
真实的数据库选型，用户下次问"我们用什么数据库"时得到一个"oracle"。

### 4.4 预算不够时的降级

```python
r = engine.recall("所有技术决策", scope=scope, budget_tokens=120)
print(r.tokens_used, r.truncated, r.degraded)
for item in r.items:
    print(item.tier, item.key)   # full / hit / trunc
```

看到大量 `trunc` 说明预算太小或 atom 太长。调预算治标，
把 atom 写短治本。

### 4.5 隔离：两个用户不会串

```python
a = Scope("acme", "alice", "chat")
b = Scope("acme", "bob", "chat")
engine.remember("我偏好中文", scope=a)
engine.recall("偏好", scope=b).items   # []
```

`Scope` 用 `\x1f` 拼接而不是冒号，就是为了防止
`tenant="acme", subject="bob:admin"` 和 `tenant="acme:bob", subject="admin"`
撞车。自己拼 scope key 是 bug。

### 4.6 删除但留证据

```python
engine.forget(atom_id, reason="用户要求删除", requested_by="alice")
```

正文清空，`digest` 保留，`forget_log` 记下理由。**必须给理由** ——
没有理由的删除事后无法审计，等于没审计。

### 4.7 自检

```python
for check in engine.doctor():
    if not check["ok"]:
        print(check["group"], check["name"], check["detail"])
```

41 项断言。行为不对时先跑这个，比推理"我破坏了哪条不变量"快得多。

---

## 5. 七条踩坑清单

来自实际调试，每一条都曾经导致过"说不清哪里错"：

1. **`recall` 的字段叫 `tokens_used`，不是 `used_tokens`。** 已经坑过一次。
2. **`claims` 在 `stats()` 里是 dict 不是 int。** 要取 `st["claims"]["current"]`。
3. **`ClaimKey` 有 `.scope` 和 `.key`，没有 `.name`。** 取 key 字符串是 `claim.key.key`。
4. **账本序列化后的 digest 字段叫 `d`。** 读 `entry.to_dict()["d"]`。
5. **`ChainVerifier` 收 `Journal` 对象，不是路径字符串。**
6. **`MigrationReport.applied` 是 int（迁移了几个版本），不是 list。**
7. **`make_atom` 的 `created_at` 不会自动补。** 测试里漏传会得到一个
   空时间戳，然后 digest 对不上，找半天。

---

## 6. 最小可运行脚本

```python
from memlane import Engine, Scope

engine = Engine.open("data/demo.db", journal="data/demo.jsonl",
                     preset="balanced")
scope = Scope("demo", "user", "chat")

engine.remember("以后都用中文跟我说话", scope=scope)
engine.remember("后端统一用 PostgreSQL", scope=scope)
engine.remember("部署只能安排在周四", scope=scope)

for item in engine.recall("技术选型和部署", scope=scope, budget_tokens=200).items:
    print("%-22s %s" % (item.key, item.value))

bad = [c for c in engine.doctor() if not c["ok"]]
print("自检：%d 项失败" % len(bad))
```
