"""账本层测试。

验证三类性质：

1. **链完整性**：改任意一条历史都能被检出（不是"报个错"，是能指到 seq）
2. **重放完备**：账本能重建出库里的 atom 与 claim（覆盖率 100%）
3. **滚动/压缩不删数据**：压缩后原段仍在 ``archive/``
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, ".")

from memlane.contract import Atom, Claim, ClaimKey, Scope, iso_now
from memlane.contract.atom import make_atom
from memlane.ledger import (
    ChainVerifier,
    Journal,
    JournalEntry,
    Replayer,
    anchor_digest,
    compact_journal,
    cover_ratio,
    entry_digest,
    rotate_if_needed,
)
from memlane.store import AtomStore, ClaimStore, connect, run_migrations


def _entry(seq, kind="append", scope="s", payload=None, prev=""):
    e = JournalEntry(seq=seq, kind=kind, ts=iso_now(), scope=scope,
                     payload=payload or {}, prev=prev)
    e.digest = entry_digest(e)
    return e


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="memlane_ledger_")
        self.path = os.path.join(self.tmp, "journal.jsonl")
        self.j = Journal(self.path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestJournal(LedgerCase):
    def test_append_and_read(self):
        self.j.append(_entry(1))
        self.assertEqual(len(self.j.read_all()), 1)

    def test_last(self):
        self.j.append(_entry(1))
        self.j.append(_entry(2))
        self.assertEqual(self.j.last().seq, 2)

    def test_size_grows(self):
        self.j.append(_entry(1))
        self.assertGreater(self.j.size(), 0)

    def test_line_count(self):
        self.j.append(_entry(1))
        self.j.append(_entry(2))
        self.assertEqual(self.j.line_count(), 2)

    def test_half_line_tolerated(self):
        self.j.append(_entry(1))
        with open(self.path, "a", encoding="utf-8", newline="\n") as f:
            f.write('{"seq":2,"kind":"app')      # 模拟写入被中断
        entries = self.j.read_all()
        self.assertEqual(len(entries), 2)
        self.assertFalse(entries[1].ok)
        self.assertIn("不可解析", entries[1].parse_error)

    def test_truncate_corrupt_tail(self):
        self.j.append(_entry(1))
        with open(self.path, "a", encoding="utf-8", newline="\n") as f:
            f.write('{"seq":2')
        dropped = self.j.truncate_corrupt_tail()
        self.assertGreater(dropped, 0)
        self.assertEqual(len([e for e in self.j.read_all() if e.ok]), 1)

    def test_no_truncate_when_clean(self):
        self.j.append(_entry(1))
        self.assertEqual(self.j.truncate_corrupt_tail(), 0)

    def test_append_many(self):
        n = self.j.append_many([_entry(i) for i in range(1, 6)])
        self.assertEqual(n, 5)

    def test_missing_file_ok(self):
        j = Journal(os.path.join(self.tmp, "nope.jsonl"))
        self.assertEqual(j.read_all(), [])
        self.assertEqual(j.size(), 0)


class TestChain(LedgerCase):
    def _build(self, n=5):
        prev = ""
        for i in range(1, n + 1):
            e = _entry(i, prev=prev)
            self.j.append(e)
            prev = e.digest
        return prev

    def test_clean_chain(self):
        self._build()
        rep = ChainVerifier(self.j).verify()
        self.assertTrue(rep.ok, rep.problems)
        self.assertEqual(rep.verified, 5)

    def test_tampered_body_detected(self):
        self._build()
        with open(self.path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        # 改第 3 行的 payload
        lines[2] = lines[2].replace('"body":{}', '"body":{"tampered":1}')
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        rep = ChainVerifier(self.j).verify()
        self.assertFalse(rep.ok)
        self.assertEqual(rep.first_bad_seq, 3)

    def test_gap_detected(self):
        prev = ""
        for i in (1, 2, 4):                    # 跳过 3
            e = _entry(i, prev=prev)
            self.j.append(e)
            prev = e.digest
        rep = ChainVerifier(self.j).verify()
        self.assertFalse(rep.ok)

    def test_prev_link_broken_detected(self):
        self._build(3)
        entries = self.j.read_all()
        with open(self.path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        import json
        obj = json.loads(lines[2])
        obj["prev"] = "deadbeef"
        lines[2] = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"))
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        rep = ChainVerifier(self.j).verify()
        self.assertFalse(rep.ok)

    def test_head_digest(self):
        prev = self._build(3)
        self.assertEqual(ChainVerifier(self.j).head_digest(), prev)

    def test_anchor_digest_stable(self):
        prev = self._build(3)
        rep = ChainVerifier(self.j).verify()
        a = anchor_digest(rep, prev)
        b = anchor_digest(rep, prev)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 32)

    def test_find_gaps(self):
        prev = ""
        for i in (1, 3):
            e = _entry(i, prev=prev)
            self.j.append(e)
            prev = e.digest
        self.assertEqual(ChainVerifier(self.j).find_gaps(), [2])


class TestReplay(LedgerCase):
    def setUp(self):
        super().setUp()
        self.db = connect(":memory:")
        run_migrations(self.db)
        self.atoms = AtomStore(self.db)
        self.claims = ClaimStore(self.db)
        self.scope = Scope("t", "u", "s")

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def _write(self, seq, atoms, claims, prev=""):
        e = JournalEntry(seq=seq, kind="append", ts=iso_now(),
                         scope=self.scope.key,
                         payload={"atoms": [a.to_dict() for a in atoms],
                                  "claims": [c.to_dict() for c in claims]},
                         prev=prev)
        e.digest = entry_digest(e)
        self.j.append(e)
        return e.digest

    def test_plan_counts(self):
        a = make_atom(self.scope, "hello", iso_now())
        c = Claim(key=ClaimKey(self.scope, "a.b"), value="x")
        self._write(1, [a], [c])
        plan = Replayer(self.j).plan()
        self.assertEqual(plan.atoms, 1)
        self.assertEqual(plan.claims, 1)

    def test_apply_rebuilds(self):
        a = make_atom(self.scope, "hello", iso_now())
        c = Claim(key=ClaimKey(self.scope, "a.b"), value="x", atom_id=a.id)
        self._write(1, [a], [c])
        out = Replayer(self.j).apply(self.atoms, self.claims)
        self.assertEqual(out.atoms_written, 1)
        self.assertEqual(out.claims_written, 1)
        self.assertEqual(self.atoms.get(a.id).text, "hello")
        self.assertEqual(self.claims.current(ClaimKey(self.scope, "a.b")).value,
                         "x")

    def test_replay_is_idempotent(self):
        a = make_atom(self.scope, "hello", iso_now())
        self._write(1, [a], [])
        rp = Replayer(self.j)
        rp.apply(self.atoms, self.claims)
        rp.apply(self.atoms, self.claims)
        self.assertEqual(self.atoms.count(), 1)

    def test_seen_atoms_deduped(self):
        a = make_atom(self.scope, "hello", iso_now())
        self._write(1, [a], [])
        self._write(2, [a], [])
        plan = Replayer(self.j).plan()
        out = Replayer(self.j).apply(self.atoms, self.claims)
        self.assertEqual(out.atoms_written, 1)

    def test_bad_atom_recorded_as_error(self):
        e = JournalEntry(seq=1, kind="append", ts=iso_now(),
                         scope=self.scope.key,
                         payload={"atoms": [{"bad": "record"}]}, prev="")
        e.digest = entry_digest(e)
        self.j.append(e)
        out = Replayer(self.j).apply(self.atoms, self.claims)
        self.assertTrue(out.errors)

    def test_cover_ratio(self):
        a = make_atom(self.scope, "hello", iso_now())
        self._write(1, [a], [])
        plan = Replayer(self.j).plan()
        self.assertEqual(cover_ratio(plan, 1), 1.0)
        self.assertLess(cover_ratio(plan, 4), 1.0)


class TestRotateCompact(LedgerCase):
    def test_rotate_creates_new_segment(self):
        for i in range(1, 30):
            self.j.append(_entry(i, payload={"pad": "x" * 200}))
        rep = rotate_if_needed(self.j, max_bytes=1024)
        self.assertTrue(rep.rotated)
        self.assertTrue(os.path.exists(rep.old_path))
        self.assertTrue(os.path.exists(rep.new_path))

    def test_no_rotate_below_threshold(self):
        self.j.append(_entry(1))
        rep = rotate_if_needed(self.j, max_bytes=10 ** 7)
        self.assertFalse(rep.rotated)

    def test_compact_moves_to_archive(self):
        for i in range(1, 5):
            seg = self.j if i == 1 else Journal(
                os.path.join(self.tmp, "journal-%06d.jsonl" % (i - 1)))
            seg.append(_entry(i, payload={"atoms": [
                make_atom(Scope("t", "u", "s"), "t%d" % i, iso_now()).to_dict()],
                "claims": []}))
        rep = compact_journal(self.tmp, keep_recent=1, dry_run=True)
        self.assertEqual(rep.segments, 3)

    def test_compact_apply_archives(self):
        scope = Scope("t", "u", "s")
        prev = ""
        for i in range(1, 5):
            path = os.path.join(self.tmp, "journal%04d.jsonl" % i)
            jj = Journal(path)
            atom = make_atom(scope, "t%d" % i, iso_now())
            e = JournalEntry(seq=i, kind="append", ts=iso_now(),
                             scope=scope.key,
                             payload={"atoms": [atom.to_dict()],
                                      "claims": []}, prev=prev)
            e.digest = entry_digest(e)
            jj.append(e)
            prev = e.digest
        rep = compact_journal(self.tmp, keep_recent=1, dry_run=False)
        self.assertTrue(os.path.isdir(rep.archive_dir))
        self.assertTrue(os.path.exists(rep.snapshot))
        archived = os.listdir(rep.archive_dir)
        self.assertEqual(len(archived), rep.segments)


if __name__ == "__main__":
    unittest.main()
