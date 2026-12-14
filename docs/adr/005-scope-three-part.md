# ADR-005：作用域用三段式 + `\x1f` 分隔

- **状态**：已接受
- **日期**：2026-12-14
- **影响面**：contract/scope、store 全部表

## 背景

记忆必须隔离。同一个实例上可能同时服务：

- 多个租户（SaaS 场景）
- 同一个人的不同用途（工作 / 个人 / 不同项目）
- 同一个项目的不同阶段（开发 / 运维）

最简单的做法是加一列 `user_id`。但这个方案很快撞墙：

- 加了 `user_id` 之后要 `project_id` 吗？要 `channel_id` 吗？
  Slack 机器人天然有 workspace / channel / user 三层
- 每加一层就改表结构、改索引、改全部查询
- 组合查询（"这个 workspace 下所有 channel 的今日摘要"）需要
  写一堆 `WHERE ... AND ...`，容易漏条件导致越权

## 决策

**用一条字符串 key 表达所有隔离维度，三段式固定：**

```
tenant \x1f subject \x1f stream
```

- `tenant`：组织/客户边界。最外层，越权代价最大
- `subject`：主体。通常是人，也可以是 channel / device / 服务账号
- `stream`：同一主体下的用途分流。默认 `default`

### 为什么用 `\x1f` 而不是 `:` 或 `/`

这是本 ADR 最重要的一条。

`subject` 经常是 user id，而 user id **本身就可能含冒号或 @**：

```
alice@acme.com
user:1042
slack:U0A1B2C3
```

如果用 `:` 拼接：

```
Scope("acme", "user:1042")  → "acme:user:1042"
Scope("acme:user", "1042")  → "acme:user:1042"     ← 完全相同！
```

两个不同的作用域得到同一个 key。这就是**注入**，后果是越权读数据。

`\x1f` 是 ASCII 的 Unit Separator，正常文本里绝不会出现
（它是为分隔字段设计的）。用它拼接，上面的例子变成：

```
"acme␟user:1042␟default"
"acme:user␟1042␟default"     ← 完全不同
```

`examples/09` 里有一段代码直接断言这两者不相等，
就是为了防止有人日后"优化"成用冒号。

## 为什么是固定三段，不用 N 段

考虑过 `tenant/subject/a/b/c` 这种任意段数。放弃了：

- 段数不定 → 解析要处理边界 → 每处调用都要判空
- 取"前两段"这种操作在不定长下没有明确语义
- 固定三段 + 一个开放的 `stream` 已经覆盖了实测到的所有场景

如果真的需要第四层，正确做法是**在 stream 里再编码**
（`stream = "proj-atlas/dev"`），而不是改 key 结构。
这样至少改的是数据，不是格式。

## 后果

**好的方面**

- 加一层隔离不需要改表：`stream` 已经在那儿了
- 所有查询天然带 scope 条件，不可能"忘记过滤"
  （`AtomStore` 的每个方法第一个参数都是 scope）
- 前缀查询很自然：`LIKE 'acme␟alice␟%'` 拿到这个人的全部 stream

**代价**

- 人看着别扭。`acme␟alice␟default` 不如 `acme/alice` 直观。
  所以 CLI 层做双向转换：输入 `/`，存储 `\x1f`
- 不能对单个维度建索引（只有一个 `scope_key` 列）。
  但实际查询几乎总是"全三段匹配"，所以没影响
- 长度有限制（每段 ≤128 字符）。超长会自动报错而不是截断 ——
  截断会导致两个不同作用域撞在一起

## 一个具体的越权案例

`examples/09` 演示过的场景：SaaS 客户 A 和客户 B 都有一个叫
`alice` 的用户。如果 scope 只有 `subject=alice`，A 的事实会漏给 B。
加上 tenant 前缀后，`a␟alice` 和 `b␟alice` 是两个完全独立的 key，
共享同一个库也不会串。

## 相关

- `contract/scope.py` 的 `_clean` 校验（拒绝空、超长、控制字符）
- `examples/09_decay_curves.py` 不涉及，但 `05_scope_isolation.py` 和
  `09`（早期版本）演示了隔离
- `store/schema.py` 里每张隔离表都有 `scope_key` 列 + 索引
