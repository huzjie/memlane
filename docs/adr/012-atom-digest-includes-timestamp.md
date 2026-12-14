# ADR-012：atom 的 digest 必须含 created_at

- **状态**：已接受
- **日期**：2026-12-14
- **影响面**：contract/atom、store/atoms

## 背景

atom 的 id 是从内容算出来的摘要：`at_` + `blake2b(canonical_json(atom))[:32]`。

这样做的好处是**内容寻址**：同样的内容必然得到同样的 id，
天然去重，不需要额外查重。

第一版实现时，digest 里包含了 `kind`、`text`、`scope`、`source`，
**唯独没包含 `created_at`**，理由是"时间不是内容的一部分"。

## 问题

同一秒里说了两句一模一样的话：

```
T0: "好的"
T0: "好的"        ← 用户重复了一次，或者两个客户端同时发
```

两条 atom 的 digest 完全相同 → id 相同 →
第二次 `insert` 时 `INSERT OR REPLACE` 直接覆盖第一条。

结果是：只有一条记录，但发生了两次交互。

这个 bug 的表现很隐蔽：

- 不报错
- 记录数看起来"少了 1"，但用户不会去数
- 更糟的是**用户的重复本身可能是信号**
  （"我说了两遍你还没听懂"），被静默吞掉了
- 如果两条来自不同客户端，就等于丢了其中一个客户端的信息

发现它的路径是：测试里写"同一段文本写两次，应该有 2 条 atom"，
结果断言失败。

## 决策

**digest 包含 `created_at`。**

```python
def digest(self) -> str:
    return stable_hash({
        "kind": self.kind,
        "text": self.text,
        "scope": self.scope.key,
        "created_at": self.created_at,   # ← 关键
        "source": self.source.to_dict(),
    }, salt="atom")
```

## 这不会破坏"内容寻址"吗

会，但这个代价是想要的。

内容寻址的目标是"同样的内容得到同样的 id"，用来去重。
但**去重应该是业务决策，不是哈希的副作用**。

现在的语义更明确：

| 场景 | 结果 |
| --- | --- |
| 同一段文本，同一时间，同一 scope | 同一个 id，去重 ✅ |
| 同一段文本，不同时间 | 不同 id，都保留 ✅ |
| 同一段文本，不同 scope | 不同 id，都保留 ✅ |

第一行那个"同一时间"是很窄的窗口 —— 只有真正的重复提交
（网络重试、双击）才会落在同一秒。

而同秒重复提交这件事，本来就应该用**幂等键**处理，不是靠哈希。
哈希去重是"碰巧能工作"，幂等键是"设计上能工作"。

## 幂等 vs 去重：两件不同的事

这两个经常被混为一谈。明确区分：

| | 幂等（idempotency） | 去重（dedup） |
| --- | --- | --- |
| 目标 | 同一个请求发 N 次，结果等于发 1 次 | 相同内容只存一份 |
| 判据 | 显式的 `idempotency_key` | 内容哈希 |
| 谁决定 | 调用方 | 存储层 |
| 语义 | "这是重试" | "这重复了" |

memlane 两个都做了，但分工明确：
- `idempotency_key` 在 writer 层，命中就直接返回 `replay=True`
- digest 在 store 层，只在极端情况下（同时间同内容）碰巧合并

## 另一个被顺带修掉的问题

`tombstone()` 清空正文，但 digest 保留原值。

```python
def tombstone(self) -> "Atom":
    # 不重算 digest：tombstone 是状态变更，不是内容变更
    return replace(self, text="", status="tombstoned")
```

为什么这是对的：删除了记忆，但"这条曾经存在过"这件事还要可验证。
拿着原始内容的人，可以算出它的 digest，然后在库里查到
"这条确实存在过，现在被 tombstone 了"。

如果 tombstone 时重算 digest（变成空内容的哈希），
这个验证链就断了 —— 谁都能造一条"空内容的 tombstone"。

## 代价

- **不能靠 id 判重**。要判"这条是不是已经存过"，
  必须查 `(scope_key, digest)` 组合索引，或者用幂等键
- **id 不稳定**。同一个 atom 对象，如果 `created_at` 变了，id 就变了。
  所以 `Atom` 设计成 frozen（除 `text`、`status` 外不可变）
- **`created_at` 精度只到秒**。同一秒内的两条真重复还是会合并。
  可接受：那种情况应该用幂等键

## 一句话教训

**"内容哈希"里到底什么算内容，是个业务决策，不是技术决策。**
把 `created_at` 排除在外，看起来更"纯粹"，
但代价是把"用户说了一遍还是两遍"这个信息丢掉了。

## 相关

- `contract/atom.py` 的 `digest` / `tombstone`
- `store/atoms.py` 的 `insert`（`INSERT OR IGNORE` 而非 REPLACE）
- `examples/07_idempotency.py` 演示了幂等键的正确用法
