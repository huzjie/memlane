# ADR-004：存储用 SQLite 单文件，不做"可插拔存储"

- **状态**：已接受
- **日期**：2026-12-14
- **影响面**：store 全部

## 背景

"可插拔存储"是记忆系统里最常见的过度设计。典型形态是：

```python
class StorageBackend(Protocol):
    def save(self, item): ...
    def search(self, query): ...
    def delete(self, id): ...

class SQLiteBackend(StorageBackend): ...
class PostgresBackend(StorageBackend): ...
class RedisBackend(StorageBackend): ...
```

看起来很专业。但实际结果是：

- 三套实现里只有一套被真正用过（通常是 SQLite 或 Postgres）
- 另外两套没有完整测试，写着写着就烂了
- 抽象层本身限制了每套实现的独有能力
  （比如 SQLite 的 WAL、Postgres 的 `tsvector`、Redis 的 TTL）
- 每次加功能要改三处，实际只验证一处

## 决策

**只做 SQLite，且明确不做抽象层。**

三条：

1. **`Database` 类直接暴露 `sqlite3.Connection`**
   写入层（`store/`）直接写 SQL，不经过 ORM，不经过协议层。
   想看看数据长什么样，`sqlite3 memlane.db` 就完了。

2. **依赖 SQLite 的独有能力，不做压平**
   - `PRAGMA journal_mode=WAL`（读写不互斥）
   - `PRAGMA busy_timeout`（并发重试）
   - `BEGIN IMMEDIATE`（提前拿写锁，避免锁升级死锁）
   - `ON CONFLICT DO UPDATE`（upsert 语义）
   - 单文件 + `VACUUM`（压缩）

   这些如果走抽象层全都要丢，而它们恰好是"并发正确性"的全部来源。

3. **迁移体系自己做（6 个版本），不用 Alembic**
   `store/schema.py` 里一个 `MIGRATIONS` 列表，每项是一个
   升版本函数。要加字段就往后追加一条。
   代价是要自己保证幂等，收益是零依赖 + 完全可控
   （可以用 `PRAGMA user_version` 判断，不用额外表）。

## 为什么不抽象

因为**抽象的成本是立刻付的，收益是假想的**。

具体来说：

- 要支持 Postgres，得写方言适配、连接池、事务隔离级别、
  JSON 类型的差异。这部分工作量本身就等于重写一遍 store 层
- 而真正需要 Postgres 的用户，需求往往也不同
  （高并发、多机、行级权限），不是"换个驱动"能解决的
- 与其做半吊子的抽象，不如把 SQLite 这条路走透：
  把并发、迁移、索引、GC 都做对

## 代价

- **不能跨机器**。NFS 上 WAL 直接失效，这是硬限制。
  需要分布式就得换实现，而不是配置一下
- **写入并发有限**。SQLite 只有单写者，实测上限约
  500-2000 次/秒（含 fsync）。超过这个量级要批量或分库
- **数据库文件会膨胀**。需要定期 `VACUUM`（`gc.vacuum()` 提供了一个）

## 什么情况下应该重写而不是适配

明确写下判据，避免"要不要抽象"反复争论：

| 需求 | 该怎么做 |
| --- | --- |
| 跨机器共享 | 重写 store 层，接口保持不变 |
| 万级写入 QPS | 先批量，再考虑换库 |
| 需要向量检索 | 加一个独立的向量索引，不替换主存储 |
| 需要行级权限 | 用 scope 隔离（已经够用），不要动存储 |
| 只是想换个 SQL 方言 | **不要动**，没意义 |

最后一行是刻意的：换方言是唯一"看起来像需求但其实不是"的。

## 相关

- ADR-003（零依赖）—— SQLite 是唯一零依赖还能用的关系库
- `store/db.py` 里的 PRAGMA 设置都有注释说明为什么
- `store/schema.py` 的 6 个迁移版本
