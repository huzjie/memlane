#!/usr/bin/env python3
"""示例 12：账本篡改检测——链式哈希能证明什么、不能证明什么。

先说清楚它**不能**做的：

    ❌ 不能防住能同时改数据库和账本文件的人
    ❌ 不能证明"这条记忆是真实的"（只证明"没被改过"）
    ❌ 不能替代备份

它能做的只有一件，但很关键：

    ✅ 任何对历史回执的**单点修改**，都会让校验失败
    ✅ 能定位到**第一条**被改的记录

这已经足够覆盖最常见的场景：程序 bug 意外改了数据、
迁移脚本写错了行、磁盘位翻转、多人误操作。

跑法：python examples/12_tamper_detection.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memlane import Engine, Scope                              # noqa: E402
from memlane.ledger.chain import ChainVerifier, entry_digest    # noqa: E402
from memlane.ledger.journal import Journal                     # noqa: E402


def reread(path: str) -> list:
    with open(path, "r", encoding="utf-8") as fh:
        return [l for l in fh.read().splitlines() if l.strip()]


def rewrite(path: str, lines: list) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for l in lines:
            fh.write(l.rstrip("\n") + "\n")


def verify(path: str):
    return ChainVerifier(Journal(path)).verify()


def main() -> None:
    d = tempfile.mkdtemp(prefix="memlane-ex12-")
    engine = Engine.open(None, base_dir=d)
    try:
        sc = Scope.parse("acme/alice")
        print("=== 1. 建立一段正常历史 ===\n")
        for i, t in enumerate([
            "部署只在周四",
            "改到周二",
            "数据库用 PostgreSQL",
            "端口定在 8080",
            "我对花生过敏",
        ], 1):
            engine.remember(t, scope=sc, idempotency_key="ex12-%d" % i)

        st = engine.stats()
        print("  回执 %d 条，账本 %d 字节" % (st["receipts"], st["journal_bytes"]))
        rep = verify(engine.cfg.journal_path)
        print("  初始校验：%s" % ("✅ 通过" if rep.ok else "❌ 失败"))

        path = engine.cfg.journal_path
        lines = reread(path)
        print("\n  账本前三条（注意 prev 串成链，摘要字段名是 d）：")
        for line in lines[:3]:
            o = json.loads(line)
            print("    seq=%s  prev=%-12r  d=%r"
                  % (o.get("seq"), (o.get("prev") or "")[:10],
                     (o.get("d") or "")[:10]))

        print("\n=== 2. 篡改一条中间回执的 body ===\n")
        target = 2                              # 第 3 条（0-based）
        o = json.loads(lines[target])
        old_role = o["body"]["atoms"][0].get("role")
        o["body"]["atoms"][0]["role"] = "tampered"
        lines[target] = json.dumps(o, ensure_ascii=False,
                                   sort_keys=True, separators=(",", ":"))
        rewrite(path, lines)

        print("  把第 %d 条 body.atoms[0].role 从 %r 改成 'tampered'"
              % (target + 1, old_role))
        rep2 = verify(path)
        print("\n  重新校验：%s" % ("✅ 通过（❌ 这是缺陷！）"
                                   if rep2.ok else "❌ 失败（符合预期）"))
        for p in (rep2.problems or [])[:3]:
            print("     · %s" % p)

        print("\n  为什么会被发现：digest = H(seq, kind, ts, scope, idem,")
        print("  prev, body)。body 变了，重算出来的 digest 就和记录里的 d 不符。")
        print("  所以第一个报警点精确落在被改的那一条上 ——")
        print("  不用逐条 diff，直接看哪条红了。")

        print("\n=== 3. 如果连 d 一起重算呢？===\n")
        # 用 Journal 重新解析出条目对象（拿到真实的 seq/kind/ts/...），
        # 再重算 digest —— 模拟"足够聪明的篡改者"。
        entries = list(Journal(path).iter_entries())
        victim = entries[target]
        victim.payload["atoms"][0]["role"] = "tampered"
        victim.digest = ""                      # 先清空再重算
        new_d = entry_digest(victim)

        lines = reread(path)
        o = json.loads(lines[target])
        o["d"] = new_d
        lines[target] = json.dumps(o, ensure_ascii=False,
                                   sort_keys=True, separators=(",", ":"))
        rewrite(path, lines)

        print("  把 d 也重算，让这一条内部自洽（新 d=%s…）" % new_d[:10])
        rep3 = verify(path)
        print("  校验：%s" % ("✅ 通过（❌ 这是缺陷！）"
                              if rep3.ok else "❌ 失败（符合预期）"))
        for p in (rep3.problems or [])[:3]:
            print("     · %s" % p)

        print("\n  ✅ 仍然失败 —— 因为链是**双向**的：")
        print("     第 %d 条的 prev 指向第 %d 条原来的 d，" % (target + 2, target + 1))
        print("     而第 %d 条的 d 变了，后面那条的 prev 就对不上。" % (target + 1))
        print("\n  这就是链式哈希的意义：改一条要改所有后续条。")
        print("  而改最后一条又骗不过「外部锚点」—— 见第 6 节。")

        print("\n=== 4. 中间删掉一条（最常见的事故）===\n")
        lines = reread(path)
        del lines[1]
        rewrite(path, lines)
        rep4 = verify(path)
        print("  删掉第 2 条后：%s"
              % ("✅ 通过（❌ 这是缺陷！）" if rep4.ok else "❌ 失败（符合预期）"))
        gaps = ChainVerifier(Journal(path)).find_gaps()
        print("  序号断点：%s" % (gaps[:5] if gaps else "无"))
        print("\n  为什么删行藏不住？因为 seq 是单调整数，少一个就是少一个。")
        print("  这也是「seq 显式存成字段」而不是「用自增 id 代替」的原因 ——")
        print("  自增 id 被删之后看不出来，seq 有连续性可以校验。")

        print("\n=== 5. 尾部半行（进程被 kill）===\n")
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write('{"seq": 99, "kind": "remember", "ts": "2026-')
        print("  追加一行被截断的 JSON（模拟 OOM / kill -9）。")
        try:
            entries = list(Journal(path).iter_entries())
            print("  解析出 %d 条（半行被安全跳过）" % len(entries))
        except Exception as exc:                    # noqa: BLE001
            print("  ❌ 半行没有被跳过：%s" % exc)
        rep5 = verify(path)
        print("  整体校验：%s" % ("✅ 通过" if rep5.ok else "❌ 失败"))
        print("  truncated_tail=%s（识别到尾部有 %s 行截断）"
              % (rep5.truncated_tail, rep5.truncated_tail))

        print("\n  这是 append-only + 单行单次 write 的收益：")
        print("  崩溃只可能产生「尾部半行」，不可能产生「中间坏行」。")
        print("  所以读账本时只需要容忍末行不完整，中间一律严格。")

        print("\n=== 6. 定期锚定：把 head_digest 抄到外部 ===\n")
        # 先清掉刚才故意写的半行，否则 head 是空
        lines = reread(path)
        rewrite(path, [l for l in lines if l.strip().endswith("}")])
        head = ChainVerifier(Journal(path)).head_digest()
        print("  当前 head_digest = %s" % (head or "(空)"))
        print("\n  head 是「整个账本到现在为止的指纹」：")
        print("  它是最后一条的 d，而每条 d 都含前一条的 d，")
        print("  所以它等价于全部历史的累积摘要。")
        print("\n  建议做法（从轻到重）：")
        print("    · 每次健康检查往日志写一行 head    —— 成本 0，防意外")
        print("    · 每日把 head 提交到独立 Git 仓库  —— 成本低，防内部误操作")
        print("    · 上链 / 可信时间戳服务            —— 成本高，防恶意篡改")
        print("\n  选哪档取决于「谁会改这个文件」：")
        print("  只有自己人 → 日志就够；有外部审计 → 至少 Git。")

        print("\n=== 7. 一句话总结 ===\n")
        print("  账本不是为了「防止篡改」，而是为了「发现篡改并定位」。")
        print("  任何声称「绝对防篡改」的本地存储都是骗人的 ——")
        print("  只要攻击者能写文件，就能写所有文件。")
        print("  能做的是：让篡改**无法隐藏**。这就够了。")

    finally:
        engine.close()
        import shutil
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
