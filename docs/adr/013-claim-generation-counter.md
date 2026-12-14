# ADR-013：claim 用「库内世代号」保证同秒多次取代不丢历史

- **状态**：已接受
- **日期**：2026-12-14
- **影响面**：store/claims

## 背景

claim 的主键是按内容算的：

```python
def _claim_id(key, status, stamp, nonce):
    return stable_hash({"k": key, "s": status, "t": stamp, "n": nonce})[:32]
```

设计意图：同一个 key 的同一个状态，在同一个时刻应该只有一条。
新值写入时，旧值的 status 从 `current` 改成 `superseded`，
主键变了（因为 status 变了），所以能共存。

## 问题

一秒内连续改两次：

```
T0.0:  stack.database = postgresql   → current  (id=A)
T0.5:  stack.database = mysql        → postgresql becomes superseded (id=B)
                                     → mysql becomes current (id=C)
T0.9:  stack.database = sqlite       → mysql becomes superseded
```

第三步算 mysql 的 superseded id 时，`key`、`status`、`stamp`（同一秒）
全都和之前一样 —— **算出来还是 B**。

于是 `INSERT OR REPLACE` 把 B 覆盖了。

结果：`history()` 返回的演变链是
`sqlite (current) ← postgresql (superseded)`，
`mysql` 那一代凭空消失。

## 为什么这个 bug 特别难发现

因为它**不崩溃**。所有断言都过：

- `current` 是对的（sqlite）
- `history()` 返回 2 条，看起来正常（谁能想到应该是 3 条）
- 账本里有 3 条回执，也对
- 只有手工数"改了几次"才会发现少一代

这是"行为错了但不报错"的那一类，比崩溃危险得多。

发现路径是 `doctor` 里有一条断言："连续改 3 次，history 应该有 3 代"。
第一版写的是期望 2 代（因为当时就是这么实现的，写测试时无意识
地"照着实现写期望"）。后来想清楚语义应该是 3 代，才暴露出来。

## 决策

**加一个库内世代号，参与主键计算。**

```python
def _next_gen(self, conn, key: str) -> int:
    """读取-加一-写回。三个明确动作，不用 upsert 的原子表达式。"""
    row = conn.execute(
        "SELECT v FROM meta WHERE k = ?", ("gen:" + key,)).fetchone()
    nxt = (int(row[0]) if row else 0) + 1
    conn.execute(
        "INSERT INTO meta (k, v) VALUES (?, ?) "
        "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
        ("gen:" + key, str(nxt)))
    got = conn.execute(
        "SELECT v FROM meta WHERE k = ?", ("gen:" + key,)).fetchone()
    if int(got[0]) != nxt:
        raise StoreError("世代号回写校验失败")
    return nxt
```

主键变成 `_claim_id(key, status, stamp, nonce=gen)`。

## 为什么不用 `ON CONFLICT DO UPDATE SET v = v + 1`

第一版是这么写的：

```sql
INSERT INTO meta (k, v) VALUES (?, 1)
ON CONFLICT(k) DO UPDATE SET v = CAST(v AS INTEGER) + 1
```

理论上更原子。实际上踩了两个坑：

1. `v` 是 TEXT 列，`CAST(v AS INTEGER) + 1` 在 SQLite 里
   返回 INTEGER，写回 TEXT 列时格式变成 `3` 而不是 `"3"`，
   下一次 `CAST` 又正常 —— 但在某些 SQLite 版本上
   会静默变回字符串拼接（`"3" + 1 = "31"`）
2. 更根本的问题：这种写法**拿不到返回值**。
   主键需要知道新的世代号是多少，但 upsert 只告诉你
   "影响了几行"

所以改成"读-加-写"三个明确动作，最后再回读校验一次。
多两次查询（约 0.05ms），换来可读性和确定性。

## 为什么世代号按 key 存而不是全局

全局自增也能解决"同一秒碰撞"，但它会让 id 不稳定：
同一个操作在不同时间跑，得到的 id 不同（因为全局计数不同）。

按 key 存则有个好性质：**同一个 key 的第 N 代，id 总是同一个**
（在同样的 stamp 下）。这让测试可复现，也让"重放账本"
能算出和原来一样的 id。

## 代价

- **多一张 meta 表的写入**。每次 claim 写入多一次 UPDATE，
  实测 +0.1ms。可以接受
- **世代号会一直涨**。一个频繁改的 key 可能有几千代。
  但没有内存压力（只是一行整数）
- **回读校验理论上也可能失败**（如果同时有别的连接改了）。
  但写入在 `BEGIN IMMEDIATE` 事务里，写锁独占，所以不会。
  校验是防御性的 —— 万一失败就报错，而不是静默继续

## 一句话教训

**"内容寻址的主键"和"需要保留全部历史"这两个需求是冲突的。**
内容相同的两行必然撞主键。解法不是放弃内容寻址，
而是给"内容"加上一个让它唯一的维度（世代号）。

## 相关

- `store/claims.py` 的 `_claim_id` / `_next_gen` / `supersede`
- `evals/checks.py` 里"连续改 3 次 → history 3 代"的断言
- ADR-012（atom digest 含时间戳）是同一个思路的另一处应用
