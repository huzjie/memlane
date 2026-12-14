"""运行时测试（写入 / 召回 / 会话 / GC）。

这组测试对应的是「整套系统对用户可见的行为」，因此断言都落在结果上，
而不是实现细节：

* 同一句话重复发两次，只有一次真的写入（幂等）
* 取代之后 current 只剩一个值，历史仍可查
* 跨作用域召回不到别人
* 预算不够时降级而不是清空
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, ".")

from memlane.contract import Scope, iso_now
from memlane.contract.recall import RecallQuery
from memlane.runtime import Engine, RuntimeConfig, load_config, save_config
from memlane.runtime.config import DEFAULT_CONFIG
from memlane.runtime.gc import GarbageCollector


class EngineCase(unittest.TestCase):
    def setUp(self):
        # 显式注册自检层。doctor 是注入式的（runtime 不 import evals），
        # 所以测试里也要自己完成这一步 —— 这正好验证了"注入"这件事是真的：
        # 忘了注册，doctor 会明确报错而不是返回一份空白的"全部通过"。
        from memlane.evals import checks as _checks      # noqa: F401
        self.tmp = tempfile.mkdtemp(prefix="memlane_rt_")
        self.engine = Engine.open(base_dir=self.tmp)
        self.scope = Scope.parse("acme/alice/dev")

    def tearDown(self):
        self.engine.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestConfig(unittest.TestCase):
    def test_default_weights_sum_to_one(self):
        cfg = RuntimeConfig()
        total = cfg.w_relevance + cfg.w_decay + cfg.w_claim
        self.assertAlmostEqual(total, 1.0, places=6)

    def test_unknown_field_rejected(self):
        from memlane.contract.errors import ContractError
        with self.assertRaises(ContractError):
            RuntimeConfig.from_dict({"recall_budgets": 100})

    def test_roundtrip(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "c.json")
            save_config(DEFAULT_CONFIG, path)
            got = load_config(path)
            self.assertEqual(got.recall_budget, DEFAULT_CONFIG.recall_budget)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_bad_json(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "c.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            from memlane.contract.errors import ContractError
            with self.assertRaises(ContractError):
                load_config(path)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_validate_flags_weights(self):
        cfg = RuntimeConfig(w_relevance=0.9, w_decay=0.9, w_claim=0.0)
        self.assertTrue(any("权重" in p for p in cfg.validate()))

    def test_resolve_relative(self):
        cfg = RuntimeConfig(db_path="data/x.db")
        base = tempfile.gettempdir()
        resolved = cfg.resolve(base)
        self.assertTrue(os.path.isabs(resolved.db_path))
        self.assertEqual(os.path.dirname(os.path.dirname(resolved.db_path)),
                         os.path.abspath(base))


class TestWrite(EngineCase):
    def test_remember_creates_atom_and_claims(self):
        out = self.engine.remember("部署只在周四。", scope=self.scope)
        self.assertEqual(out.atoms_added, 1)
        self.assertGreaterEqual(out.claims_added, 1)
        self.assertGreater(out.seq, 0)

    def test_idempotent_by_key(self):
        a = self.engine.remember("同一句话", scope=self.scope,
                                 idempotency_key="k1")
        b = self.engine.remember("同一句话", scope=self.scope,
                                 idempotency_key="k1")
        self.assertEqual(a.seq, b.seq)
        self.assertTrue(b.replay)
        self.assertEqual(self.engine.atoms.count(self.scope), 1)

    def test_different_time_same_text_two_atoms(self):
        self.engine.remember("同一句话", scope=self.scope,
                             created_at="2026-01-01T00:00:00Z")
        self.engine.remember("同一句话", scope=self.scope,
                             created_at="2026-01-02T00:00:00Z")
        self.assertEqual(self.engine.atoms.count(self.scope), 2)

    def test_empty_text_raises(self):
        from memlane.contract.errors import ContractError
        with self.assertRaises(ContractError):
            self.engine.remember("   ", scope=self.scope)

    def test_no_extract(self):
        out = self.engine.remember("这是一句随便的话", scope=self.scope,
                                   extract=False)
        self.assertEqual(out.claims_added, 0)

    def test_tokens_recorded(self):
        self.engine.remember("中" * 200, scope=self.scope)
        self.assertGreater(self.engine.atoms.total_tokens(), 50)

    def test_journal_written(self):
        out = self.engine.remember("部署只在周四。", scope=self.scope)
        self.assertEqual(out.journal_error, "")
        self.assertGreater(self.engine.journal.size(), 0)

    def test_journal_replayable(self):
        self.engine.remember("部署只在周四。", scope=self.scope)
        from memlane.ledger.replay import Replayer
        plan = Replayer(self.engine.journal).plan()
        self.assertEqual(plan.atoms, 1)

    def test_remember_many(self):
        outs = self.engine.writer.remember_many(self.scope, [
            {"text": "部署只在周四。"},
            {"text": "数据库用 PostgreSQL。"},
        ])
        self.assertEqual(len(outs), 2)
        self.assertEqual(sum(o.atoms_added for o in outs), 2)

    def test_set_claim_normalizes(self):
        self.engine.set_claim("stack.database", "PG", self.scope)
        self.assertEqual(self.engine.claims.current(
            __import__("memlane.contract.claim", fromlist=["ClaimKey"])
            .ClaimKey(self.scope, "stack.database")).value, "postgresql")

    def test_supersede_via_remember(self):
        self.engine.remember("部署只在周四。", scope=self.scope)
        self.engine.remember("改一下，部署改到周二。", scope=self.scope)
        from memlane.contract.claim import ClaimKey
        cur = self.engine.claims.current(ClaimKey(self.scope, "deploy.window"))
        self.assertEqual(cur.value, "tuesday")


class TestRecall(EngineCase):
    def setUp(self):
        super().setUp()
        self.engine.remember("部署只在周四，不要周一动生产。", scope=self.scope)
        self.engine.remember("数据库用 PostgreSQL，迁移到 PG 下周开始。",
                             scope=self.scope)
        self.engine.remember("回复尽量简洁，不要长篇大论。", scope=self.scope)

    def test_lexical_hit(self):
        r = self.engine.recall("部署 周四", scope=self.scope)
        self.assertGreaterEqual(r.count, 1)

    def test_claim_included(self):
        r = self.engine.recall("部署 周四", scope=self.scope)
        self.assertTrue(any(c["key"] == "deploy.window" for c in r.claims))

    def test_irrelevant_claim_excluded(self):
        r = self.engine.recall("部署 周四", scope=self.scope)
        keys = {c["key"] for c in r.claims}
        self.assertNotIn("config.port", keys)

    def test_no_query_returns_recent(self):
        r = self.engine.recall("", scope=self.scope)
        self.assertGreaterEqual(r.count, 1)

    def test_budget_respected(self):
        r = self.engine.recall("部署 数据库", scope=self.scope,
                               budget_tokens=60)
        self.assertLessEqual(r.tokens_used, 60)

    def test_tiny_budget_degrades_not_empties(self):
        r = self.engine.recall("部署 数据库 简洁", scope=self.scope,
                               budget_tokens=100)
        self.assertGreaterEqual(r.count, 1)

    def test_every_item_has_why(self):
        r = self.engine.recall("部署", scope=self.scope)
        for it in r.items:
            self.assertTrue(it.why)

    def test_alias_expands_value(self):
        # 查询"周四"能通过别名命中 thursday 这条事实
        r = self.engine.recall("周四", scope=self.scope)
        self.assertTrue(any("thursday" in str(c["value"]) for c in r.claims))

    def test_strategy_recency(self):
        r = self.engine.recall("", scope=self.scope, strategy="recency")
        self.assertGreaterEqual(r.count, 1)

    def test_strategy_claim_first(self):
        r = self.engine.recall("", scope=self.scope, strategy="claim_first")
        self.assertGreaterEqual(r.count, 1)

    def test_render_styles(self):
        r = self.engine.recall("部署", scope=self.scope)
        for style in ("markdown", "plain", "json"):
            self.assertTrue(r.render(style))

    def test_dropped_reported(self):
        # 40 token 预算下，长记录必须么被压缩、要么被记为 dropped，
        # 不能"看起来给全了但实际超预算"。
        self.engine.remember("很长的记录。" * 200, scope=self.scope)
        r = self.engine.recall("很长的记录", scope=self.scope,
                               budget_tokens=40)
        self.assertLessEqual(r.tokens_used, 40)
        self.assertTrue(r.dropped or r.truncated or
                        (r.items and "已压缩" in r.items[0].why))

    def test_trace(self):
        atoms = self.engine.atoms.list_scope(self.scope, limit=1)
        data = self.engine.reader.trace(atoms[0].id)
        self.assertTrue(data["found"])

    def test_trace_missing(self):
        self.assertFalse(self.engine.reader.trace("at_nope")["found"])


class TestIsolation(EngineCase):
    def test_cross_subject_invisible(self):
        a = Scope("acme", "alice", "dev")
        b = Scope("acme", "bob", "dev")
        self.engine.remember("密码是 hunter2", scope=a)
        r = self.engine.recall("密码", scope=b)
        self.assertNotIn("hunter2", " ".join(i.text for i in r.items))

    def test_cross_tenant_invisible(self):
        a = Scope("t1", "u", "s")
        b = Scope("t2", "u", "s")
        self.engine.remember("租户一的秘密", scope=a)
        self.assertEqual(self.engine.recall("秘密", scope=b).count, 0)

    def test_claims_isolated(self):
        from memlane.contract.claim import ClaimKey
        a = Scope("acme", "alice", "dev")
        b = Scope("acme", "bob", "dev")
        self.engine.set_claim("k.a", "v", a)
        self.assertIsNone(self.engine.claims.current(ClaimKey(b, "k.a")))


class TestSession(EngineCase):
    def test_checkpoint_and_close(self):
        s = self.engine.session(self.scope)
        st = s.checkpoint("s1", "修登录 bug", ["定位到 auth.py"], "写测试")
        self.assertTrue(st.aligned)
        self.assertEqual(st.turn, 1)
        out = s.close("s1", "修完了登录 bug，加了两个测试")
        self.assertTrue(out["closed"])

    def test_drift_detected_on_goal_change(self):
        s = self.engine.session(self.scope)
        s.checkpoint("s2", "修登录 bug", [], "")
        st = s.checkpoint("s2", "改成做报表", [], "")
        self.assertFalse(st.aligned)

    def test_drift_detected_on_lost_done(self):
        s = self.engine.session(self.scope)
        s.checkpoint("s3", "目标", ["a", "b"], "")
        st = s.checkpoint("s3", "目标", ["a"], "")
        self.assertFalse(st.aligned)

    def test_close_memorizes(self):
        s = self.engine.session(self.scope)
        s.open("s4", self.scope)
        before = self.engine.atoms.count(self.scope)
        s.close("s4", "会话结论：部署窗口改到周二")
        self.assertEqual(self.engine.atoms.count(self.scope), before + 1)

    def test_list_open(self):
        s = self.engine.session(self.scope)
        s.checkpoint("s5", "目标", [], "")
        self.assertEqual(len(s.list_open()), 1)


class TestGC(EngineCase):
    def test_dry_run_no_deletion(self):
        self.engine.remember("一条旧记录", scope=self.scope,
                             created_at="2020-01-01T00:00:00Z")
        before = self.engine.atoms.count()
        rep = self.engine.gc.run(self.scope, dry_run=True)
        self.assertTrue(rep.dry_run)
        self.assertEqual(self.engine.atoms.count(), before)

    def test_claim_atoms_protected(self):
        self.engine.set_claim("keep.me", "value", self.scope)
        rep = self.engine.gc.run(self.scope, dry_run=True)
        self.assertEqual(rep.deleted, 0)

    def test_forget_requires_reason(self):
        from memlane.contract.errors import ContractError
        atom = self.engine.atoms.list_scope(self.scope, limit=1)
        self.engine.remember("要忘掉的内容", scope=self.scope)
        atom = self.engine.atoms.list_scope(self.scope, limit=1)[0]
        with self.assertRaises(ContractError):
            self.engine.gc.forget(atom.id, "  ")

    def test_forget_retracts_claims(self):
        from memlane.contract.claim import ClaimKey
        self.engine.remember("部署只在周四。", scope=self.scope)
        atom = self.engine.atoms.list_scope(self.scope, limit=1)[0]
        self.engine.gc.forget(atom.id, "合规要求", "ops")
        self.assertIsNone(self.engine.claims.current(
            ClaimKey(self.scope, "deploy.window")))

    def test_budget_report(self):
        self.engine.remember("x", scope=self.scope)
        rep = self.engine.gc.budget_report()
        self.assertGreaterEqual(rep["atoms"], 1)


class TestStats(EngineCase):
    def test_stats_keys(self):
        st = self.engine.stats()
        for k in ("atoms", "claims", "receipts", "seq_head", "schema_version"):
            self.assertIn(k, st)

    def test_doctor_all_pass(self):
        results = self.engine.doctor()
        bad = [r.name for r in results if not r.ok]
        self.assertEqual(bad, [])

    def test_verify_ledger(self):
        self.engine.remember("部署只在周四。", scope=self.scope)
        rep = self.engine.verify_ledger()
        self.assertTrue(rep.ok, rep.problems)


class TestDecayWiring(EngineCase):
    """衰减配置必须真的接到召回排序上。

    这组测试的存在理由：曾经 ``configs/presets/*.json`` 里写着完整的
    ``decay`` 段，但 ``RuntimeConfig`` 没有对应字段，``Reader`` 里更是
    硬编码了 30 天指数。结果是"改配置不影响排序"，而且不报错。
    这类"配置静默失效"必须靠测试钉死，因为它没有任何可见症状。
    """

    def test_config_has_decay_field(self):
        self.assertTrue(hasattr(self.engine.cfg, "decay"))

    def test_decay_round_trips_through_dict(self):
        cfg = self.engine.cfg
        d = cfg.to_dict()
        self.assertIn("decay", d)
        self.assertIsInstance(d["decay"], dict)
        from memlane.runtime.config import RuntimeConfig
        again = RuntimeConfig.from_dict(d)
        self.assertEqual(again.decay.kind, cfg.decay.kind)
        self.assertEqual(again.decay.half_life_seconds,
                         cfg.decay.half_life_seconds)

    def test_decay_changes_ranking(self):
        from memlane.contract.atom import make_atom
        from memlane.contract.timeutil import iso_now, shift
        from memlane.contract.decay import Decay

        sc = self.scope
        for days, text in ((1, "今天：部署改到周三"),
                           (365, "一年前：项目叫 atlas")):
            atom = make_atom(sc, text,
                             created_at=shift(iso_now(), seconds=-days * 86400))
            self.engine.atoms.insert(atom)
            self.engine.index.index(atom.id, sc, text)

        self.engine.cfg.decay = Decay("exponential", 7 * 86400, 0.0)
        fast = self.engine.recall("部署 项目", scope=sc, budget_tokens=600)
        self.engine.cfg.decay = Decay("power", 365 * 86400, 0.0)
        slow = self.engine.recall("部署 项目", scope=sc, budget_tokens=600)

        fast_scores = {i.text[:6]: i.score for i in fast.items}
        slow_scores = {i.text[:6]: i.score for i in slow.items}
        self.assertNotEqual(fast_scores, slow_scores,
                            "两套衰减曲线给出了完全相同的分数，"
                            "说明 cfg.decay 没有被读")

    def test_atom_meta_decay_wins(self):
        """单条记忆可以自带 decay，优先级高于全局配置。"""
        from memlane.contract.atom import make_atom
        from memlane.contract.decay import Decay

        sc = self.scope
        atom = make_atom(sc, "被钉住的关键约束：不能删库",
                         created_at=iso_now(),
                         meta={"decay": {"kind": "none",
                                         "half_life_seconds": 86400,
                                         "floor": 0.99}})
        self.engine.atoms.insert(atom)
        self.engine.index.index(atom.id, sc, atom.text)

        self.engine.cfg.decay = Decay("exponential", 60, 0.0)   # 极快衰减
        r = self.engine.recall("删库", scope=sc, budget_tokens=400)
        hit = [i for i in r.items if "删库" in i.text]
        self.assertTrue(hit)
        self.assertGreater(hit[0].decay, 0.9,
                           "atom 自带 decay=none 时应保持接近 1.0")

    def test_preset_loads_into_config(self):
        import glob
        import os
        from memlane.runtime.config import RuntimeConfig
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = sorted(glob.glob(os.path.join(root, "configs", "presets",
                                              "*.json")))
        if not paths:
            self.skipTest("没有预设目录")
        for p in paths:
            cfg = RuntimeConfig.load_preset(p)
            total = cfg.w_relevance + cfg.w_decay + cfg.w_claim
            self.assertAlmostEqual(total, 1.0, places=6,
                                   msg="%s 权重和不是 1" % os.path.basename(p))
            self.assertGreater(cfg.recall_budget, 0)
            self.assertLess(cfg.decay.floor, 1.0)

    def test_preset_weights_map_to_fields(self):
        from memlane.runtime.config import RuntimeConfig
        cfg = RuntimeConfig.from_preset({
            "weights": {"relevance": 0.5, "decay": 0.3, "claim": 0.2},
            "recall": {"budget_tokens": 777, "strategy": "recency"},
            "decay": {"kind": "step", "half_life_seconds": 3600, "floor": 0.1},
            "gc": {"dry_run": False, "keep_recent_per_scope": 42},
        })
        self.assertAlmostEqual(cfg.w_relevance, 0.5)
        self.assertAlmostEqual(cfg.w_decay, 0.3)
        self.assertAlmostEqual(cfg.w_claim, 0.2)
        self.assertEqual(cfg.recall_budget, 777)
        self.assertEqual(cfg.recall_strategy, "recency")
        self.assertEqual(cfg.decay.kind, "step")
        self.assertFalse(cfg.gc_dry_run)
        self.assertEqual(cfg.gc_max_atoms_per_scope, 42)


class TestDoctorInjection(unittest.TestCase):
    """doctor 走注册表注入，runtime 不 import evals。"""

    def test_runtime_does_not_import_evals(self):
        import ast
        import os
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(root, "memlane", "runtime", "engine.py")
        with open(path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        bad = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if "evals" in mod:
                    bad.append((node.lineno, mod))
        self.assertEqual(bad, [], "runtime.engine 不应 import evals，"
                                  "否则分层方向倒流")

    def test_doctor_raises_without_registration(self):
        import tempfile
        import shutil
        from memlane.runtime.engine import Engine, DOCTOR_REGISTRY
        from memlane.contract.errors import MemlaneError

        saved = list(DOCTOR_REGISTRY)
        DOCTOR_REGISTRY.clear()
        d = tempfile.mkdtemp()
        eng = Engine.open(None, base_dir=d)
        try:
            with self.assertRaises(MemlaneError):
                eng.doctor()
        finally:
            eng.close()
            shutil.rmtree(d, ignore_errors=True)
            DOCTOR_REGISTRY[:] = saved


if __name__ == "__main__":
    unittest.main()
