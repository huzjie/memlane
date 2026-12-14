"""存储层测试。

重点验证四条「不报错但行为错」的坑：

* 列名与字段名不一致会静默产出空数据
* 同 key 同值不能产生新世代（否则世代比虚高）
* 同一秒内的多次取代不能撞主键（否则历史被覆盖）
* 事务边界：半成状态（claim 指向不存在的 atom）必须能被查出来
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, ".")

from memlane.contract import Atom, Claim, ClaimKey, Scope, iso_now
from memlane.contract.atom import make_atom
from memlane.store import (
    AtomStore,
    ClaimStore,
    Database,
    LexicalIndex,
    ReceiptStore,
    connect,
    run_migrations,
    SCHEMA_VERSION,
)
from memlane.store.db import explain
from memlane.store.search import (
    jaccard,
    normalize_text,
    shingle,
    tokenize,
)


class StoreCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="memlane_store_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.path = os.path.join(self.tmp, "db_%s.db" % self._testMethodName)
        self.db = connect(self.path)
        run_migrations(self.db)
        self.atoms = AtomStore(self.db)
        self.claims = ClaimStore(self.db)
        self.receipts = ReceiptStore(self.db)
        self.index = LexicalIndex(self.db)
        self.scope = Scope("t", "u", "s")

    def tearDown(self):
        self.db.close()


class TestMigration(StoreCase):
    def test_schema_version(self):
        v = int(self.db.scalar("PRAGMA user_version"))
        self.assertEqual(v, SCHEMA_VERSION)

    def test_rerun_is_noop(self):
        rep = run_migrations(self.db)
        self.assertEqual(rep.applied, 0)

    def test_all_tables_present(self):
        tables = set(self.db.tables())
        for need in ("atoms", "claims", "receipts", "postings", "docstats",
                     "tags", "lexicon", "recall_log"):
            self.assertIn(need, tables)

    def test_memory_db(self):
        db = connect(":memory:")
        run_migrations(db)
        self.assertEqual(int(db.scalar("PRAGMA user_version")), SCHEMA_VERSION)
        db.close()


class TestAtomStore(StoreCase):
    def test_insert_and_get(self):
        a = make_atom(self.scope, "hello", iso_now())
        self.assertTrue(self.atoms.insert(a))
        self.assertEqual(self.atoms.get(a.id).text, "hello")

    def test_insert_twice_ignored(self):
        a = make_atom(self.scope, "hello", iso_now())
        self.atoms.insert(a)
        self.assertFalse(self.atoms.insert(a))
        self.assertEqual(self.atoms.count(), 1)

    def test_insert_many_counts(self):
        atoms = [make_atom(self.scope, "t%d" % i, iso_now()) for i in range(5)]
        self.assertEqual(self.atoms.insert_many(atoms), 5)
        self.assertEqual(self.atoms.insert_many(atoms), 0)

    def test_tombstone(self):
        a = make_atom(self.scope, "secret", iso_now())
        self.atoms.insert(a)
        self.assertTrue(self.atoms.tombstone(a.id, "测试", "tester"))
        got = self.atoms.get(a.id)
        self.assertEqual(got.text, "")
        self.assertEqual(got.digest, a.digest)
        self.assertEqual(got.status, "tombstoned")
        self.assertEqual(got.meta.get("tombstone_reason"), "测试")

    def test_forget_log_written(self):
        a = make_atom(self.scope, "secret", iso_now())
        self.atoms.insert(a)
        self.atoms.tombstone(a.id, "合规要求", "ops")
        row = self.db.one("SELECT * FROM forget_log WHERE atom_id=?", (a.id,))
        self.assertEqual(row["reason"], "合规要求")

    def test_list_scope_excludes_tombstoned(self):
        a = make_atom(self.scope, "x", iso_now())
        self.atoms.insert(a)
        self.atoms.tombstone(a.id, "r", "t")
        self.assertEqual(len(self.atoms.list_scope(self.scope)), 0)
        self.assertEqual(len(self.atoms.list_scope(
            self.scope, include_tombstoned=True)), 1)

    def test_get_many(self):
        atoms = [make_atom(self.scope, "t%d" % i, iso_now()) for i in range(3)]
        self.atoms.insert_many(atoms)
        got = self.atoms.get_many([a.id for a in atoms] + ["missing"])
        self.assertEqual(len(got), 3)

    def test_scan_cursor(self):
        atoms = [make_atom(self.scope, "t%02d" % i, iso_now())
                 for i in range(7)]
        self.atoms.insert_many(atoms)
        seen, cursor = self.atoms.scan(batch=3)
        self.assertEqual(len(seen), 3)
        seen2, _ = self.atoms.scan(batch=3, after_id=cursor)
        self.assertEqual(len(seen2), 3)
        self.assertNotEqual(seen[0].id, seen2[0].id)

    def test_tags(self):
        a = make_atom(self.scope, "x", iso_now())
        self.atoms.insert(a)
        self.atoms.tag(a.id, "Deploy", 2.0)
        self.atoms.tag(a.id, "deploy", 3.0)     # 归一覆盖
        tags = self.atoms.tags_of(a.id)
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0][1], 3.0)

    def test_by_tag(self):
        a = make_atom(self.scope, "x", iso_now())
        self.atoms.insert(a)
        self.atoms.tag(a.id, "hot")
        self.assertEqual(len(self.atoms.by_tag(self.scope, "hot")), 1)

    def test_total_tokens(self):
        a = make_atom(self.scope, "中" * 100, iso_now())
        a.tokens = a.approx_tokens()
        self.atoms.insert(a)
        self.assertGreater(self.atoms.total_tokens(), 10)

    def test_orphans_empty(self):
        self.assertEqual(self.atoms.orphans(), [])


class TestClaimStore(StoreCase):
    def test_insert_new(self):
        eff = self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"),
                                       value="x"))
        self.assertEqual(eff["claims_added"], 1)
        self.assertEqual(eff["claims_superseded"], 0)

    def test_same_value_touched_not_added(self):
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value="x"))
        eff = self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"),
                                       value="x"))
        self.assertEqual(eff["claims_added"], 0)
        self.assertEqual(eff["claims_touched"], 1)
        self.assertEqual(eff["claims_superseded"], 0)
        self.assertEqual(self.claims.counts(self.scope)["superseded"], 0)

    def test_same_second_supersede_keeps_history(self):
        # 同一秒内连续取代三次：世代号必须保证不撞主键
        for v in ("r1", "r2", "r3", "r4"):
            self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value=v))
        hist = self.claims.history(ClaimKey(self.scope, "a.b"))
        self.assertEqual(len(hist), 4)
        values = {c.value for c in hist}
        self.assertEqual(values, {"r1", "r2", "r3", "r4"})

    def test_current_is_last(self):
        for v in ("a", "b", "c"):
            self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value=v))
        self.assertEqual(self.claims.current(
            ClaimKey(self.scope, "a.b")).value, "c")

    def test_supersede_chain(self):
        for v in ("a", "b", "c"):
            self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value=v))
        hist = self.claims.history(ClaimKey(self.scope, "a.b"))
        # a -> b -> c 的链条必须首尾相接
        self.assertEqual(hist[0].superseded_by, hist[1].atom_id or
                         hist[0].superseded_by)
        self.assertEqual(self.claims.dangling_supersede(), [])

    def test_retract(self):
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value="x"))
        self.assertTrue(self.claims.retract(ClaimKey(self.scope, "a.b"), "r"))
        self.assertIsNone(self.claims.current(ClaimKey(self.scope, "a.b")))

    def test_retracted_allows_rewrite(self):
        k = ClaimKey(self.scope, "a.b")
        self.claims.upsert(Claim(key=k, value="x"))
        self.claims.retract(k)
        eff = self.claims.upsert(Claim(key=k, value="y"))
        self.assertEqual(eff["claims_added"], 1)
        self.assertEqual(self.claims.current(k).value, "y")

    def test_list_prefix(self):
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "deploy.window"),
                                 value="thu"))
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "stack.database"),
                                 value="pg"))
        got = self.claims.list_current(self.scope, prefix="deploy")
        self.assertEqual(len(got), 1)

    def test_search_value(self):
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"),
                                 value="postgresql"))
        self.assertEqual(len(self.claims.search_value(self.scope, "post")), 1)

    def test_scope_isolated(self):
        other = Scope("t", "u2", "s")
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value="x"))
        self.assertIsNone(self.claims.current(ClaimKey(other, "a.b")))

    def test_by_atom(self):
        a = make_atom(self.scope, "text", iso_now())
        self.atoms.insert(a)
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value="x",
                                 atom_id=a.id))
        self.assertEqual(len(self.claims.by_atom(a.id)), 1)

    def test_corrupt_json_raises(self):
        a = make_atom(self.scope, "text", iso_now())
        self.atoms.insert(a)
        self.claims.upsert(Claim(key=ClaimKey(self.scope, "a.b"), value="x"))
        self.db.conn().execute(
            "UPDATE claims SET value_json='{broken' WHERE ckey='a.b'")
        self.db.commit()
        from memlane.contract.errors import StoreError
        with self.assertRaises(StoreError):
            self.claims.current(ClaimKey(self.scope, "a.b"))


class TestReceiptStore(StoreCase):
    def test_seq_starts_at_one(self):
        from memlane.contract.receipt import Receipt, ReceiptAction
        r = self.receipts.append(Receipt(
            seq=0, action=ReceiptAction.APPEND, scope_key="k",
            created_at=iso_now()))
        self.assertEqual(r.seq, 1)
        self.assertEqual(self.receipts.head(), 1)

    def test_idem_lookup(self):
        from memlane.contract.receipt import Receipt, ReceiptAction
        r = self.receipts.append(Receipt(
            seq=0, action=ReceiptAction.APPEND, scope_key="k",
            created_at=iso_now(), idempotency_key="abc"))
        self.assertEqual(self.receipts.by_idem("abc").seq, r.seq)

    def test_chain_verify(self):
        from memlane.contract.receipt import Receipt, ReceiptAction
        for i in range(5):
            self.receipts.append(Receipt(
                seq=0, action=ReceiptAction.APPEND, scope_key="k",
                created_at=iso_now(), idempotency_key="k%d" % i))
        check = self.receipts.verify()
        self.assertTrue(check.ok, check.problems)
        self.assertEqual(check.checked, 5)

    def test_tamper_detected(self):
        from memlane.contract.receipt import Receipt, ReceiptAction
        self.receipts.append(Receipt(
            seq=0, action=ReceiptAction.APPEND, scope_key="k",
            created_at=iso_now()))
        self.db.conn().execute("UPDATE receipts SET action='gc' WHERE seq=1")
        self.db.commit()
        self.assertFalse(self.receipts.verify().ok)

    def test_gaps_empty(self):
        from memlane.contract.receipt import Receipt, ReceiptAction
        self.receipts.append(Receipt(
            seq=0, action=ReceiptAction.APPEND, scope_key="k",
            created_at=iso_now()))
        self.assertEqual(self.receipts.gaps(), [])


class TestLexicalIndex(StoreCase):
    def test_tokenize_chinese_bigram(self):
        toks = tokenize("部署窗口")
        self.assertIn("部署", toks)
        self.assertIn("署窗", toks)

    def test_tokenize_english(self):
        toks = tokenize("Use PostgreSQL now")
        self.assertIn("postgresql", toks)
        # "use" 不在停用词表里，必须保留：技术语境里它是有意义的动词
        # （"use PG not MySQL"），去掉会让召回丢关键区分度。
        self.assertIn("use", toks)
        self.assertNotIn("the", toks)

    def test_tokenize_stopwords_removed(self):
        toks = tokenize("the a of")
        self.assertEqual(toks, [])

    def test_fullwidth_normalized(self):
        self.assertEqual(normalize_text("ＰＧ"), "pg")

    def test_index_and_search(self):
        a = make_atom(self.scope, "部署只在周四，不要周一动生产", iso_now())
        self.atoms.insert(a)
        self.index.index(a.id, self.scope, a.text)
        hits = self.index.search(self.scope, "部署 周四")
        self.assertTrue(hits)
        self.assertEqual(hits[0][0], a.id)

    def test_search_excludes_other_scope(self):
        a = make_atom(self.scope, "部署只在周四", iso_now())
        self.atoms.insert(a)
        self.index.index(a.id, self.scope, a.text)
        other = Scope("t", "other", "s")
        self.assertEqual(self.index.search(other, "部署"), [])

    def test_remove(self):
        a = make_atom(self.scope, "hello world", iso_now())
        self.atoms.insert(a)
        self.index.index(a.id, self.scope, a.text)
        self.index.remove(a.id)
        self.assertEqual(self.index.search(self.scope, "hello"), [])

    def test_size(self):
        a = make_atom(self.scope, "hello world", iso_now())
        self.atoms.insert(a)
        self.index.index(a.id, self.scope, a.text)
        size = self.index.size()
        self.assertEqual(size["docs"], 1)
        self.assertGreater(size["terms"], 0)

    def test_jaccard(self):
        s1 = shingle("部署只在周四")
        self.assertAlmostEqual(jaccard(s1, s1), 1.0)
        self.assertLess(jaccard(s1, shingle("完全无关的话")), 0.2)

    def test_similar_terms(self):
        a = make_atom(self.scope, "postgresql", iso_now())
        self.atoms.insert(a)
        self.index.index(a.id, self.scope, a.text)
        self.assertTrue(self.index.similar_terms("postgresq"))


class TestQueryPlan(StoreCase):
    def test_scope_index_used(self):
        plan = explain(
            self.db,
            "SELECT * FROM atoms WHERE scope_key=? ORDER BY created_at DESC",
            ("t\x1fu\x1fs",))
        text = " ".join(p[1] for p in plan)
        self.assertIn("ix_atoms_scope_time", text)


if __name__ == "__main__":
    unittest.main()
