# API 参考

对外接口刻意做小：一个入口、一个写、一个读、一个维护。其余可达但不承诺。

```python
from memlane import Engine
from memlane.contract.scope import Scope

engine = Engine.open(config_path="./memlane.json", base_dir=".")
scope = Scope.parse("acme/alice/chat")
```

`Engine.open(config_path, base_dir, overrides)` 三个参数都可选：

- `config_path` 不存在时用 `DEFAULT_CONFIG`，不报错 —— 这是为了让
  "第一次跑起来"不需要先写配置文件。
- `base_dir` 是相对路径的解析基准。默认当前目录。
- `overrides` 是扁平字典，只覆盖 `RuntimeConfig` 上已有的字段，
  未知键被静默忽略（有意为之：让 `overrides` 可以跨版本传递）。

配置不合法时抛 `ContractError`，消息里列出全部问题而不是第一个。
一次说清所有问题，免得改一个再跑一次。

---

## `Scope`

三段式冻结键。可哈希，能当 dict key。

```python
scope = Scope.parse("acme/alice/chat")
scope.key          # "acme\x1fuser-alice\x1fchat"
scope.tenant       # "acme"
scope.subject
scope.stream
```

三段用 `\x1f`（单元分隔符）拼接，不是 `:` 或 `|`。标识符里常含 `:` 和
`@`；用可见分隔符拼会让 `tenant="acme", subject="bob:admin"` 和
`tenant="acme:bob", subject="admin"` 撞成同一个键。
`__post_init__` 还会拒绝段内的控制字符，所以分隔符本身也塞不进来。

规则：

- 三段都必填，去空白后非空。
- 每段最多 128 字符。
- 只去首尾空白，中间空格允许。
- `scope.key` 是构造 scope 键的唯一正确方式。手动拼字符串是 bug，
  存储层每个查询都滤 `scope_key` 列，没有前缀匹配来救你。

---

## `Engine.remember`

```python
outcome = engine.remember("以后都用中文跟我说话", scope=scope)
```

真实签名：

```python
remember(self, text, scope=None, *, kind="message", role="user",
         created_at="", source=None, meta=None,
         idempotency_key="", extract=None, actor="user") -> WriteOutcome
```

| 关键字 | 默认 | 含义 |
| --- | --- | --- |
| `kind` | `"message"` | 记录类型。自由字符串，仅用于分类。 |
| `role` | `"user"` | 说话者：`user` / `assistant` / `system`。 |
| `created_at` | 空 | 空则取当前时间。**显式传入才能保证可复现。** |
| `source` | `None` | 来源标记（`SourceRef`）：工具名、文件路径、URL。 |
| `meta` | `None` | 任意 JSON。`meta.decay` 覆盖该条 atom 的衰减。 |
| `idempotency_key` | `""` | 同键重放是无操作。 |
| `extract` | `None` | `None` 跟随配置，`False` 只存不提炼。 |
| `actor` | `"user"` | 谁写的。记在 receipt 上。 |

返回 `WriteOutcome`：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `atom` | `Atom` | 已存储的 atom，带 `id` 与 `digest`。 |
| `claims` | `list[Claim]` | 提炼产物。可能为空。 |
| `superseded` | `list[Claim]` | 被这次写入取代的旧 claim。 |
| `skipped` | `bool` | 幂等键已用过时为 `True`。 |
| `receipt` | `Receipt` | 账本记录。`receipt.seq` 是序号。 |

`remember` 不会因为"抽不出东西"而报错。一句没有偏好的普通句子是常态。
它**会**为这些情况抛 `ContractError`：scope 不合法、数据库已关闭、
账本写入失败 —— 三者都意味着这次写入没有发生。

### 取代语义

claim 以 `(scope, key)` 为键。为同一个键写第二个值不会覆盖第一个：
旧 claim 标 `superseded` 并带 `superseded_by` 指针，新 claim 以递增的
generation 插入 `current`。什么都不被覆盖，所以永远能回答
"我周二那天认为什么"。

```python
engine.remember("数据库用 MySQL", scope=scope)
engine.remember("数据库改回 PostgreSQL", scope=scope)
# stack.database -> postgresql (current, gen 2)
# stack.database -> mysql      (superseded, gen 1)
```

### `remember_many`

```python
engine.remember_many(scope, [{"text": "..."}, {"text": "...", "kind": "note"}],
                     actor="import")
```

批量写，一个事务。`items` 是 dict 列表，每项至少要有 `text`。
比逐条 `remember` 快，但**规则提炼的开销不变** —— 瓶颈在正则，
不在事务次数。要真正加速，关掉 `auto_extract`。

### `set_claim`

```python
engine.set_claim("deploy.window", "thursday", scope=scope, confidence=0.95)
```

绕过规则表，直接写入一条 claim。用于两条场景：程序化迁移，
以及测试里构造精确的初始状态。`confidence` 默认 0.95（高于任何规则），
所以它总是赢过规则抽出来的值。

---

## `Engine.recall`

```python
result = engine.recall("部署时间", scope=scope, budget=800)
for item in result.items:
    print(item.key, item.value, item.tier)
```

| 关键字 | 默认 | 含义 |
| --- | --- | --- |
| `budget` | 配置值 | 返回 token 的硬上限。 |
| `limit` | 配置值 | 考虑的最大候选 claim 数。 |
| `strategy` | 配置值 | `balanced` / `recency` / `claim_first` / `hybrid` / `exact`。 |

返回 `RecallResult`：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `items` | `list[RecallItem]` | 按分数降序。 |
| `claims` | `list[Claim]` | 被选中的 claim 对象（带世代信息）。 |
| `tokens_used` | `int` | 实际消耗。永不超过预算。 |
| `budget_tokens` | `int` | 本次使用的预算。 |
| `truncated` | `bool` | 因预算丢弃了内容时为 `True`。 |
| `dropped` | `int` | 因预算被丢弃的候选数。 |
| `strategy` | `str` | 本次实际使用的策略。 |
| `elapsed_ms` | `float` | 耗时。 |

**字段名是 `tokens_used`，不是 `used_tokens`。** 这个坑真实踩过。

每条 `RecallItem` 带 `key`、`value`、`atom_id`、`score`、`tier`
（`full` / `hit` / `trunc`）、`text`、`created_at`。

### 三档降级

剩余预算装不下整条 atom 时，引擎降级这条而不是丢弃：

1. `full` — 完整原文
2. `hit` — 只给命中的那一句
3. `trunc` — 该句的前缀

所以一条异常长的 atom 无法吃掉整个预算。如果很多召回里 `trunc` 占多数，
要么预算太小，要么 atom 太长 —— 问题在上游，不在召回。

### 衰减只影响排序，不影响收录

`Decay` 四条曲线：`exponential` / `power` / `step` / `none`。
解析顺序：`atom.meta.decay` → `config.decay` → 30 天指数默认。

衰减只重排。低频但关键的记忆 —— 过敏史、禁止发版日 —— 不能被时间
挤出结果集。这就是 `pinned_prefs` 和 `research_notes` 预设用
`kind: "none"` 的原因。

---

## 遗忘与回收

遗忘不在 `Engine` 上，在 `GarbageCollector` 上。这是有意的：
遗忘是危险操作，不该和日常写读放在同一个显眼的入口。

```python
from memlane.runtime.gc import GarbageCollector

gc = GarbageCollector(engine.cfg, engine.db, engine.atoms)
ok = gc.forget(atom_id, reason="用户要求删除", requested_by="alice")
report = gc.run(scope, dry_run=True)
```

### `forget(atom_id, reason, requested_by="")`

清空 `text`、置 `status = "forgotten"`、保留 `digest` 与 `created_at`，
并写一条 `forget_log` 记录理由。atom 存在且被修改时返回 `True`。

`reason` 在签名里可以传空，但空理由会让审计链失效，`doctor` 会标出来。

### `run(scope, dry_run=None)`

`dry_run=None` 时取配置里的 `gc_dry_run`，**默认 `True`**。

`GCReport` 的字段全是数字，不是列表：

| 字段 | 含义 |
| --- | --- |
| `dry_run` | 本次是否只预演 |
| `candidates` | 候选数 |
| `deleted` | 实际删除数（预演时为 0） |
| `orphan_postings` | 清理掉的孤立倒排项 |
| `orphan_docstats` | 清理掉的孤立文档统计 |
| `protected_by_claim` | 因仍支撑当前 claim 被保护 |
| `protected_by_age` | 因太新被保护 |
| `protected_by_recent` | 因在最近 N 条内被保护 |
| `scopes` | 涉及的作用域数 |

**先看 `protected_by_claim`。** 它大说明 GC 想删掉还在干活的数据，
是保留窗口设得太激进，不是数据该清。

---

## `Engine.doctor`

```python
checks = engine.doctor()   # [{"name":..., "group":..., "ok":..., "detail":...}]
```

41 项断言，分组 `integrity` / `recall` / `ledger` / `isolation` / `gc` /
`perf`。每项是普通 dict，方便按组过滤进你自己的监控。

检查项住在 `memlane.evals.checks`，导入时注册进 `DOCTOR_REGISTRY`。
`runtime` 不 import `evals` —— 这个方向被 `tools/check_layers.py` 禁止，
注册表是用来反转依赖的。若没有任何注册，`doctor()` 抛错而不是返回空列表。
**静默全绿的 doctor 比失败的 doctor 更危险。**

---

## `Engine.stats`

```python
st = engine.stats()
st["atoms"]              # {"total": 120, "live": 118, "forgotten": 2}
st["claims"]["current"]  # 47
st["claims"]["superseded"]  # 31
```

注意 `st["claims"]` 是 dict，不是 int；`st["atoms"]` 也是 dict。
这个形状坑过写日志代码的人。

---

## `Engine.session`

```python
sess = engine.session(scope)
sess.checkpoint()      # 复述「目标 / 已完成 / 下一步」
sess.load()
sess.close()
Session.list_open(...)  # 未关闭的会话
```

长会话里模型跑偏是常态。`checkpoint()` 的产出可以直接塞回 system
message 把注意力拉回来。

---

## `Engine.verify_ledger`

```python
report = engine.verify_ledger()   # ChainReport
```

走一遍 `prev` 链，报告第一处分歧。中间被抽走的条目由 `find_gaps()` 抓 ——
单纯向前遍历会让这种篡改通过。

---

## `Claim` 与 `Atom`

```python
from memlane.contract.atom import make_atom
from memlane.contract.claim import Claim, ClaimKey

atom = make_atom(scope, "text", created_at=iso_now(), kind="message")
atom.id, atom.digest, atom.tokens

claim = Claim(key=ClaimKey(scope, "stack.database"), value="postgresql",
              confidence=0.86, atom_id=atom.id, created_at=iso_now())
```

`ClaimKey` 暴露 `.scope` 和 `.key` —— **没有 `.name`**。取键字符串是
`claim.key.key`，读起来别扭，但事实如此。

`make_atom` 的 `created_at` 不会自动补。漏传会得到一个空时间戳，
然后 digest 对不上，排查半天。

atom 的 digest 包含时间戳。同一内容在不同时间写入得到不同 digest，
这是刻意的：它让重放可被发现。

---

## 账本

```python
from memlane.ledger.journal import Journal
from memlane.ledger.chain import ChainVerifier

journal = Journal("data/journal.jsonl")
for entry in journal.iter_entries():
    entry.payload, entry.digest, entry.to_dict()["d"]

report = ChainVerifier(journal).verify()
report.ok, report.first_bad_seq
```

序列化后的 digest 字段名是 `d`，对象上是 `digest`。
`ChainVerifier` 收 `Journal` 对象，不是路径字符串。
`Journal(path).iter_entries()`，不是 `.entries`。

---

## 错误

一切抛 `ContractError`（`MemlaneError` 的别名），带 `hint` 属性，
一句话说明可能原因。捕获后打印 `.hint` 通常就够定位，不需要堆栈。

| 情况 | 行为 |
| --- | --- |
| scope 段为空或非法 | 抛 `ContractError` |
| 向已关闭的引擎写入 | 抛 `ContractError` |
| 账本追加失败 | 抛 `ContractError`（写入未发生） |
| schema 版本不匹配 | 抛 `ContractError`，带迁移提示 |
| `forget` 不存在的 atom | 返回 `False`，不抛 |
| `recall` 零候选 | 返回空结果，不抛 |

---

## 线程与进程

一个线程一个 `Engine`。SQLite 连接默认不跨线程共享；`connect` 设了
`check_same_thread=False` 并在内部串行化写，但不同线程的读仍各用各的游标。

多个**进程**可以写同一个库。WAL 模式加 `busy_timeout` 处理争用。
账本每条记录一次 `write` 后 `fsync`，所以交错误写产出的仍是合法的链 ——
条目不会被切在边界上。
