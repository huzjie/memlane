#!/usr/bin/env python3
"""示例 13：并发写入、幂等、多进程——真实部署里会遇到的四个坑。

单线程跑通很容易，难的是"两个进程同时写同一个库"。这个示例把
四个坑一个个演示出来，每个都给可复制的做法。

    坑 1  WAL 模式与 busy_timeout：不加就报 "database is locked"
    坑 2  幂等键：重试导致的重复写入，比丢数据更难查
    坑 3  instance_id：跨实例的幂等键撞车
    坑 4  写热点：多线程抢同一个 scope 时的退避策略

跑法：python examples/13_concurrency.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope                        # noqa: E402
from memlane.contract.errors import ContractError        # noqa: E402


def main() -> None:
    d = tempfile.mkdtemp(prefix="memlane-ex13-")

    print("=== 坑 1：多线程并发写同一个库 ===\n")
    engine = Engine.open(None, base_dir=d)
    try:
        sc = Scope.parse("acme/alice")
        errors = []
        results = []

        def worker(tid: int) -> None:
            for i in range(20):
                try:
                    out = engine.remember(
                        "线程 %d 的第 %d 条记录" % (tid, i),
                        scope=sc,
                        idempotency_key="t%d-i%d" % (tid, i))
                    results.append(out)
                except Exception as exc:            # noqa: BLE001
                    errors.append("%s: %s" % (type(exc).__name__, exc))

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(4)]
        t0 = time.time()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.time() - t0

        print("  4 线程 × 20 条 = 80 次写入")
        print("  成功 %d 条，失败 %d 条，耗时 %.2fs"
              % (len(results), len(errors), elapsed))
        if errors:
            print("  首批错误：%s" % errors[:3])

        st = engine.stats()
        print("  库里原子数：%d（应为 80）" % st["atoms"])
        print("  账本回执：  %d（应为 80）" % st["receipts"])
        print("\n  为什么没报 'database is locked'：")
        print("    · 开库时设了 PRAGMA journal_mode=WAL（读写不互斥）")
        print("    · 设了 PRAGMA busy_timeout=5000（抢锁最多等 5 秒）")
        print("    · 每个线程独立连接（sqlite3 的连接不是线程安全的）")
        print("    · 写事务用 BEGIN IMMEDIATE（一开始就拿写锁，避免升级死锁）")
        print("\n  四条缺一条就会在并发下偶发失败。而且偶发最难查，")
        print("  所以这些 PRAGMA 是写在 Database 构造里的，不给开关。")

        print("\n=== 坑 2：重试导致的重复写入 ===\n")
        text = "数据库用 PostgreSQL"
        before = engine.atoms.count()
        out1 = engine.remember(text, scope=sc, idempotency_key="retry-demo")
        out2 = engine.remember(text, scope=sc, idempotency_key="retry-demo")
        out3 = engine.remember(text, scope=sc, idempotency_key="retry-demo")
        after = engine.atoms.count()
        print("  同一段文字 + 同一个幂等键，写三次：")
        print("    第 1 次：atoms_added=%d replay=%s"
              % (out1.atoms_added, out1.replay))
        print("    第 2 次：atoms_added=%d replay=%s"
              % (out2.atoms_added, out2.replay))
        print("    第 3 次：atoms_added=%d replay=%s"
              % (out3.atoms_added, out3.replay))
        print("  原子数变化：%d → %d（只多 1 条）" % (before, after))

        print("\n  为什么幂等键不能省：")
        print("  网络超时、进程重启、重试队列，都会让同一个请求发两遍。")
        print("  没有幂等键，结果是「记忆里有两份一样的」，")
        print("  而召回时它们会互相挤占预算 —— 表现得像「记忆变蠢了」。")

        print("\n  注意 replay 标记：调用方可以据此判断「这次是重放，")
        print("  什么都没发生」，而不是误以为写入成功。")

        print("\n=== 坑 3：跨实例的幂等键撞车 ===\n")
        # 两个不同目录的实例，都用默认作用域，同一秒写同一句话
        d2 = tempfile.mkdtemp(prefix="memlane-ex13-b-")
        e2 = Engine.open(None, base_dir=d2)
        try:
            sc_default = Scope.parse("default/default")
            o1 = engine.remember("同一句话", scope=sc_default)
            o2 = e2.remember("同一句话", scope=sc_default)
            print("  实例 A 写入：atoms_added=%d" % o1.atoms_added)
            print("  实例 B 写入：atoms_added=%d" % o2.atoms_added)
            if o2.atoms_added == 1:
                print("  ✅ B 的写入没有被误判为重放")
            print("\n  自动生成的幂等键长这样：")
            print("    <instance_id>:<scope_key>:<digest>:<bucket>")
            print("  其中 instance_id 是 init 时生成的 <目录名>-<hash8>。")
            print("\n  早期没有 instance_id，两个测试目录在同一秒写同一句话，")
            print("  第二个会被判成 replay 直接跳过 —— 数据静默丢失，")
            print("  而日志里只有一行 'replay=True'，看起来完全正常。")
        finally:
            e2.close()
            import shutil
            shutil.rmtree(d2, ignore_errors=True)

        print("\n=== 坑 4：写热点与退避 ===\n")
        print("  SQLite 只有一个写者。当 N 个线程争抢时，理论吞吐 ≈ 1/单次写耗时。")
        print("  实测单次写（含 fsync）约 0.5-2ms，所以理论上限 500-2000 次/秒。")
        print("\n  超过这个量级的正确做法不是「优化 SQLite」，而是换思路：")
        print("    ① 批量写：remember_many 一次事务写 N 条，摊薄 fsync")
        print("    ② 分库：按 tenant 拆成多个文件（多租户场景天然可拆）")
        print("    ③ 换存储：真的需要万级 QPS 就不该用嵌入式库")

        t0 = time.time()
        n = 200
        # remember_many 的签名是 (scope, items)，items 是 dict 列表
        outs = engine.writer.remember_many(
            sc, [{"text": "批量记录 %d" % i} for i in range(n)], actor="bench")
        bulk = time.time() - t0
        print("\n  实测（同一台机器，200 条）：")
        print("    remember_many：%.0f ms，写入 %d 条，均摊 %.2f ms/条"
              % (bulk * 1000, sum(o.atoms_added for o in outs),
                 bulk * 1000.0 / max(1, n)))
        print("\n  这里的耗时**主要不是事务**，而是规则提炼（每条 1-3ms）。")
        print("  批量省下的是 N-1 次 fsync（每次约 0.5-2ms），")
        print("  所以在提炼开销大的场景下，批量带来的提升有限。")
        print("\n  想再快只有两条路：")
        print("    ① 关掉 auto_extract（只存原始记录，事后再补提炼）")
        print("    ② 调大 min_confidence，让低置信规则不参与（规则少了就快）")
        print("\n  这也是为什么 remember_many 的定位是「导入工具」，")
        print("  而不是「高频写入的快路径」—— 高频写入本身就不该是这个量级。")

        print("\n=== 5. 一张表：什么时候该担心什么 ===\n")
        print("  | 场景                 | 关注点              | 做法              |")
        print("  |----------------------|---------------------|-------------------|")
        print("  | 单进程、单线程       | 无                  | 默认配置即可      |")
        print("  | 单进程、多线程       | 连接隔离 + 写锁     | 每线程一连接      |")
        print("  | 多进程、同一台机     | WAL + busy_timeout  | 已内置            |")
        print("  | 多进程、跨机器       | **不要做**          | 换服务端库        |")
        print("  | 高写入量             | 事务次数            | remember_many     |")
        print("\n  最后一行是刻意写的：memlane 定位是「单机嵌入式」，")
        print("  跨机器的共享存储用 SQLite 是错的 —— NFS 上 WAL 直接失效。")
        print("  要分布式，应该在这个接口后面换实现，而不是硬撑。")

    finally:
        engine.close()
        import shutil
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
