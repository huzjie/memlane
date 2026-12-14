# data/

运行时数据目录。**这里的东西不进版本库。**

| 文件 | 是什么 |
| --- | --- |
| `memlane.db` | SQLite 库。atoms、claims、索引、`forget_log` 全在这一个文件里。 |
| `memlane.db-wal` | WAL 日志。进程异常退出时会留下，下次打开自动恢复。 |
| `memlane.db-shm` | 共享内存索引。同样是 SQLite 的工作文件。 |
| `journal.jsonl` | 只追加的哈希链账本。**这个文件丢了就失去了追责依据。** |
| `archive/` | 账本滚动后的归档。按大小切分，digest 保留。 |

## 为什么数据库和账本是两个文件

数据库是可重建的，账本不是。

`memlane.db` 里的 claims 可以从 `journal.jsonl` 重放出来 ——
`memlane ledger` 做的就是这件事。反过来说，如果有人直接改了数据库
却没经过账本，`verify` 会发现 digest 对不上。

这个分工决定了备份策略：

- **journal.jsonl 必须备份，而且要异地。** 它是唯一凭据。
- `memlane.db` 可以只做常规快照。最坏情况从账本重建。

## 不该做的事

**不要手动改 `memlane.db`。** 用 `sqlite3` 改一行 claim，账本不会知道，
下次 `verify` 会报链断 —— 而你可能已经忘了自己干过什么。

**不要 `rm data/*` 然后期望"重新开始"。** 删库会留下账本，
账本说有而库里没有，`doctor` 的 integrity 组会读出一堆孤儿条目。
要重来，两个一起删，或者 `memlane init --force`。

**不要把 `journal.jsonl` 放进 git。** 它会持续增长，且包含用户原话。

## 一次干净的清理

```bash
# 保留账本，只清可重建的部分（危险：账本是唯一凭据，确认再动）
rm -f data/memlane.db data/memlane.db-wal data/memlane.db-shm
python -m memlane ledger     # 校验账本本身是完整的
```

删库后第一次 `Engine.open` 会建空库并跑迁移。此时账本与库不一致是预期的，
`verify` 会报"库比账本少"—— 这是正常的重建起点，不是错误。

要从账本重建，用 `memlane ledger` 的 replay 路径（见 `docs/reference/cli.md`）。
