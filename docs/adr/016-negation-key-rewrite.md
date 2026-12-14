# ADR-016：否定与改口的 key 改写策略

- 状态：已采纳
- 日期：2026-12-14
- 取代：ADR-014 中的 key 改写部分（否定**判定**部分仍然有效）

## 背景

ADR-014 解决了「否定词的作用域」问题，但它给出的 key 改写方式是：

```python
key = "constraint.avoid." + key.split(".")[-1]
```

即 `deploy.forbidden_day` → `constraint.avoid.day`，
`stack.database` → `constraint.avoid.database`。

这个改写有两个后果，在当时没有暴露出来。

### 后果一：领域前缀被整体丢弃

`constraint.avoid.day` 里已经看不到 `deploy` 这个领域了。读侧如果按
`deploy.*` 前缀检索「有哪些部署相关的约束」—— 这是最常见的查询方式 ——
这条禁止令**完全不可见**。

不报错，不抛异常，只是查不到。用户会觉得"我说了别在周五发版，它没记住"，
而实际上数据在库里，只是藏在一个谁也想不到的 key 下。

### 后果二：两条规则写同一个 key 会互相取代

`pref.dont`（`constraint.avoid`）和 `deploy.never`
（`deploy.forbidden_day`）如果都改写进 `constraint.avoid` 命名空间，
一句「别在周五发版」会产出两条 claim，其中一条立刻取代另一条 ——
用户只说了三件事，记忆里只剩两件。

## 决策

否定命中、且规则 `negatable=True` 时，在 key 的**最后一段之前**插入
`avoid` 段，保留完整领域路径：

| 原 key | 改写后 |
| --- | --- |
| `stack.database` | `stack.avoid.database` |
| `deploy.forbidden_day` | `deploy.avoid.forbidden_day` |
| `pref.language.code` | `pref.language.avoid.code` |
| `constraint.avoid` | `constraint.avoid`（已经是约束，不再嵌套） |

实现：

```python
if negated and hit.rule.negatable:
    head, _, tail = key.rpartition(".")
    key = "%s.avoid.%s" % (head, tail) if head else "avoid." + tail
```

## 为什么要保留领域前缀

三条理由，按重要性排序。

**1. 检索是按前缀做的。** `recall` 的 `key_prefixes` 参数、运维脚本里的
`deploy.*` 查询、以及"给我看看所有跟数据库有关的记忆"这类自然问法，
都是前缀匹配。丢掉前缀等于把这条记忆移出了所有相关查询的视野。

**2. 冲突域要最小。** 写进 `constraint.avoid.<末段>` 意味着两个毫不相干的
领域只要末段相同（比如 `deploy.forbidden_day` 和
`pref.forbidden_day` 如果都存在）就会互相取代。保留前缀则冲突域限定在
原领域内，这是唯一安全的范围。

**3. 否定是领域的修饰，不是领域的迁移。** 「不要用 MySQL」仍然是关于
`stack.database` 这个维度的一条陈述，只是极性相反。把它搬到另一个
顶层命名空间，等于宣称它是另一类东西 —— 这会破坏「同一维度只有一条
current」的仲裁模型。

## 代价

- **key 空间变宽了。** 每个可否定规则都可能在两个命名空间下出现。
  这是可接受的：查询本来就要处理"有没有 avoid 版本"这件事。
- **旧数据需要迁移。** 如果某个部署已经写了 `constraint.avoid.window`
  形式的 key，需要改写成 `deploy.avoid.window`。本项目首次发布，
  无存量数据，不需要迁移脚本；下游如果有分叉需要自行处理。
- **`constraint.avoid` 这个裸 key 仍然存在**，用于 `pref.dont` 抽出的、
  没有领域归属的通用约束（"回复不要超过三段"）。它和
  `stack.avoid.database` 是两种不同的东西，不要混淆。

## 同批修复的另外三个问题

这次改动是在给语料库写回归测试时被逼出来的。语料一跑，三个静默错误
同时暴露。

### 1. 同 key 多命中一刀切

原实现：同一句里同一 key 命中多次，取最后一次。

这对「部署只能安排在周二或周四」是对的（收敛成周四），
但对「Web 层基于 FastAPI，别再上 Django」是错的 —— 后半句被判否定后
key 变成 `stack.avoid.framework`，前半句的 `fastapi` 是另一个 key，
所以实际上没被覆盖。但「数据库从 MySQL 迁到 PostgreSQL」里两次命中
同一个 `stack.database`，取最后一次恰好是对的，纯属运气。

真正出错的是跨分句的正向多值。现在的判据是**两次命中之间是否出现分句
标点**：

- 有分句标点 → 两条都留（是两个独立事实）
- 没有 → 收敛成后一条（是同分句内的列举或改口）

### 2. 理由从句被当成新决定

```
「算了，还是改回 PostgreSQL 吧，MySQL 的 JSON 支持太弱了」
```

前半句定下 postgresql。后半句的 `MySQL` 被同一规则再抽一次，
按"取最后一次"收敛成 `stack.database = mysql`。

**最终选型恰好反了。** 用户说得清清楚楚，系统记下了相反的结论。
这是最坏的一类错误 —— 比漏记严重得多，因为漏记用户会发现，
记反用户不会发现。

修法：两次同类命中之间，或候选值之后紧跟的一小段里，出现
「因为 / 由于 / 毕竟 / 太弱 / 太慢 / 不支持 / 有坑」等理由标记时，
丢弃后一次命中。理由是：那句里的提及是在解释为什么要换掉它，
不是提出新选择。

判据写成常量 `_REASON_CLAUSE_RE`，方便日后按真实样本扩充。

### 3. `Rule.match` 只返回第一条命中

原实现用 `re.search`，一个规则在一句里只有第一次命中被看见。
「周二或周四」的第二个值、「别用中文，用英文」的后一个值全部丢失。

改成 `match_all` + `finditer`。`match` 保留为取第一条的便捷方法，
现有调用方不受影响。

## 「宁可漏，不可错」

这三处修复都遵循同一条原则，但方向不同：

- 否定前缀丢失 → **漏**（数据在，查不到）→ 修成不漏。
- 理由从句 → **错**（数据在，内容是反的）→ 修成不错。
- 多命中一刀切 → 两种都有 → 按分句结构区分。

判断标准始终是：**错**比**漏**严重。所以遇到不确定的句子，
选择丢弃而不是猜测。`_looks_like_phrase` 的动词前缀表宁可写长一点，
也不要放过一条半截短语 —— 半截短语进了约束表，每次检索都会命中，
每次都不起作用，用户的观感是"它记了一堆没用的东西"。

## 相关

- ADR-001：claim 作为写入单位
- ADR-002：规则驱动而非模型驱动
- ADR-014：否定作用域（本 ADR 修正其 key 改写部分）
- `memlane/compiler/extract.py`：`_REASON_CLAUSE_RE`、`_collapse_hits`
- `memlane/compiler/rules.py`：`Rule.match_all`
- `corpora/`：6 份语料，35 条句子，其中 6 条负例专门守这类边界
