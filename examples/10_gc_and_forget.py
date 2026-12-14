#!/usr/bin/env python3
"""示例 10：GC 与"遗忘权"——两种删除，两套规矩。

很多人把 GC 和 forget 混为一谈，实际上它们解决的是完全不同的问题：

    |          | GC（垃圾回收）      | forget（遗忘）        |
    |----------|--------------------|----------------------|
    | 删什么   | 没人引用的孤儿数据  | 用户明确要求删除的记录 |
    | 谁发起   | 系统定时            | 人（或合规流程）       |
    | 可否恢复 | 实质上可以（有备份） | 不可恢复，且要留痕     |
    | 默认行为 | dry-run，只列清单   | 必须给理由，写 forget_log |

关键设计：**forget 不真删**。它把 atom 的正文清空（tombstone），
但保留 id、digest、时间戳和一条"为什么删"的记录。

为什么？因为"删除"和"篡改账本"是两件事。如果 forget 直接把行删掉，
账本链就断了 —— 之后无法证明"这条记忆曾经存在过、后来被合法删除"。
在医疗、金融这类要审计的场景里，"证明删除是合规的"比"删除"本身更重要。

跑法：python examples/10_gc_and_forget.py
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope                            # noqa: E402


def main() -> None:
    d = tempfile.mkdtemp(prefix="memlane-ex10-")
    engine = Engine.open(None, base_dir=d)
    try:
        sc = Scope.parse("acme/alice")

        print("=== 1. 先攒一些数据 ===\n")
        texts = [
            "部署只在周四",
            "数据库用 PostgreSQL",
            "服务端口 8080",
            "我叫老胡，别叫我先生",
            "我对花生过敏",
        ]
        for t in texts:
            engine.remember(t, scope=sc)
        st = engine.stats()
        print("  写入 %d 条，当前原子数 %d，事实数 %d"
              % (len(texts), st["atoms"], st["claims"]["current"]))

        print("\n=== 2. GC 默认是预演，一个字节都不删 ===\n")
        rep = engine.gc.run(sc)        # dry_run 默认 True
        print("  dry_run=%s" % rep.dry_run)
        print("  候选：%d 条" % rep.candidates)
        print("    受事实保护：%d 条（有 claim 引用，不能删）"
              % rep.protected_by_claim)
        print("    太新：      %d 条（还没过豁免期）" % rep.protected_by_age)
        print("    最近保留：  %d 条（每个 scope 保底留 N 条）"
              % rep.protected_by_recent)
        print("  索引残留：postings=%d docstats=%d"
              % (rep.orphan_postings, rep.orphan_docstats))
        print("  实际删除：%d 条" % rep.deleted)
        print("  清理后原子数：%d（应与之前相同）" % engine.atoms.count())
        assert engine.atoms.count() == len(texts), "dry-run 竟然删了东西"

        print("\n  为什么默认预演？因为 GC 的判据是启发式的：")
        print("  「没人引用的原子」在正常业务里也可能是重要线索 ——")
        print("  比如用户随口说的一句背景，当时没抽出事实，")
        print("  但三个月后换了个问题，它正好是答案。")
        print("  默认预演让「删除」永远是一个需要人点头的决定。")
        print("\n  注意三个保护条件的顺序（代码里也是这个顺序）：")
        print("    ① 有 claim 引用 → 绝不删（那是可复用的事实）")
        print("    ② 年龄不够      → 不删（可能还用得上）")
        print("    ③ 近 N 条       → 不删（保底留一点上下文）")

        print("\n=== 3. 真的跑一次 GC（显式 dry_run=False）===\n")
        rep2 = engine.gc.run(sc, dry_run=False)
        print("  删除 %d 条" % rep2.deleted)
        print("  剩余原子数：%d" % engine.atoms.count())

        print("\n=== 4. forget：删一条，但要给理由 ===\n")
        # 找一条要删的记录
        target = None
        for atom in engine.atoms.list_scope(sc, limit=50):
            if "花生" in atom.text:
                target = atom
                break
        if target is None:
            print("  （本轮没找到目标记录，跳过）")
        else:
            print("  目标：%s" % target.text)
            print("  删除前 status=%s  tokens=%d" % (target.status, target.tokens))

            # 不给理由会被拒
            try:
                engine.gc.forget(target.id, reason="")
                print("  ❌ 没给理由也删掉了，这是缺陷")
            except Exception as exc:                  # noqa: BLE001
                print("  ✅ 无理由被拒绝：%s" % exc)

            ok = engine.gc.forget(
                target.id,
                reason="用户行使删除权（GDPR Art.17 请求 #A-1042）",
                requested_by="privacy-officer")
            print("\n  删除完成：%s" % ("成功" if ok else "失败"))

            after = engine.atoms.get(target.id)
            print("\n  删除后：")
            print("    id 还在吗？      %s" % (after is not None))
            print("    status=          %s" % (after.status if after else "-"))
            print("    正文长度=        %d（已清空）"
                  % (len(after.text) if after else 0))
            print("    digest 还在吗？  %s"
                  % (getattr(after, "digest", "")[:16] if after else "-"))
            print("\n  这就是 tombstone：内容没了，但「它曾经存在」这个事实")
            print("  仍然可验证 —— 因为 digest 是内容的哈希，")
            print("  拿着原始内容的人可以证明「对，就是这条被删了」。")

        print("\n=== 5. forget_log：删除本身的审计轨迹 ===\n")
        rows = engine.db.query(
            "SELECT atom_id, reason, requested_by, created_at, digest "
            "FROM forget_log "
            "ORDER BY created_at DESC LIMIT 5")
        if rows:
            for r in rows:
                print("  %s  %s" % (r["created_at"], r["atom_id"]))
                print("      理由：%s" % r["reason"])
                print("      操作人：%s" % (r["requested_by"] or "-"))
                print("      内容摘要：%s…" % (r["digest"] or "")[:16])
        else:
            print("  （没有删除记录）")

        print("\n=== 6. 删除后账本仍然完整 ===\n")
        chk = engine.verify_ledger()
        print("  链校验：%s" % ("通过" if chk.ok else "失败"))
        print("  回执数：%d" % engine.stats()["receipts"])
        print("\n  关键点：forget 也写回执。所以账本里能看到「记忆 → 删除」")
        print("  的完整链路，而不是突然少了一行。")

        print("\n=== 7. 两种删除的边界，一张表说清 ===\n")
        print("  · 系统想省空间          → GC（默认预演，可回滚）")
        print("  · 用户要求删除自己的话  → forget（必须理由，留痕）")
        print("  · 单条记忆只是过时了    → 都不需要，supersede 就好")
        print("  · 事实错了要撤回        → retract（claim 层，atom 保留）")
        print("\n  第四种最容易被忽略：用户说「刚才说错了，其实是 MySQL」，")
        print("  这不是删除，是更正。用 supersede，历史两条都在，")
        print("  将来能回答「为什么当时以为是 PG」。")

    finally:
        engine.close()
        import shutil
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
