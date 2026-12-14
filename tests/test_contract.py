"""契约层测试。

重点不是「字段能不能赋值」，而是三条安全性质：

* 归一化是确定性的（同一输入两次跑出同一个 key）
* 仲裁留下历史（旧值不能消失）
* 非法输入必须报错而不是静默通过
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, ".")

from memlane.contract import (
    Atom,
    AtomKind,
    Claim,
    ClaimConflict,
    ClaimKey,
    ClaimSet,
    ContractError,
    Decay,
    Scope,
    SourceRef,
    canonical_json,
    half_life_score,
    iso_now,
    parse_iso,
    seconds_between,
    stable_hash,
    stable_hash_uint32,
)
from memlane.contract.atom import make_atom, unique_atoms
from memlane.contract.claim import normalize_key
from memlane.contract.receipt import Receipt, ReceiptAction


def _claim(scope, key, value, conf=0.8, ts=""):
    return Claim(key=ClaimKey(scope, key), value=value, confidence=conf,
                 created_at=ts)


class TestCanon(unittest.TestCase):
    def test_sort_and_compact(self):
        self.assertEqual(canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_chinese_not_escaped(self):
        self.assertIn("中", canonical_json({"k": "中文"}))

    def test_hash_is_stable(self):
        a = stable_hash({"x": [1, 2], "y": "z"})
        b = stable_hash({"y": "z", "x": [1, 2]})
        self.assertEqual(a, b)

    def test_hash_uint32_range(self):
        for word in ("记忆", "a", "", "部署窗口"):
            v = stable_hash_uint32(word)
            self.assertTrue(0 <= v < 2 ** 32)

    def test_hash_uint32_not_builtin_hash(self):
        # 内置 hash() 对 str 每进程随机化，这里必须跨调用稳定
        self.assertEqual(stable_hash_uint32("x"), stable_hash_uint32("x"))


class TestTime(unittest.TestCase):
    def test_roundtrip(self):
        now = iso_now()
        self.assertIsNotNone(parse_iso(now))

    def test_offset_accepted(self):
        self.assertEqual(parse_iso("2026-01-01T00:00:00+00:00"),
                         parse_iso("2026-01-01T00:00:00Z"))

    def test_naive_treated_as_utc(self):
        a = parse_iso("2026-01-01T00:00:00")
        self.assertEqual(a.tzinfo, timezone.utc)

    def test_seconds_between_clamps_negative(self):
        self.assertEqual(
            seconds_between("2026-01-02T00:00:00Z", "2026-01-01T00:00:00Z"),
            0.0)

    def test_bad_input_raises(self):
        with self.assertRaises(ValueError):
            parse_iso(123)


class TestScope(unittest.TestCase):
    def test_parse_forms(self):
        self.assertEqual(Scope.parse("a/b").stream, "default")
        self.assertEqual(Scope.parse("a/b/c").stream, "c")

    def test_key_roundtrip(self):
        s = Scope("t", "u:v@x", "s")
        self.assertEqual(Scope.from_key(s.key), s)

    def test_colon_in_subject_survives(self):
        # 用冒号拼接的话这里会反解失败
        s = Scope("acme", "alice:work", "dev")
        self.assertEqual(Scope.from_key(s.key).subject, "alice:work")

    def test_empty_rejected(self):
        with self.assertRaises(ContractError):
            Scope("", "u", "s")

    def test_control_char_rejected(self):
        with self.assertRaises(ContractError):
            Scope("a\x00", "u", "s")

    def test_too_long_rejected(self):
        with self.assertRaises(ContractError):
            Scope("a" * 200, "u", "s")

    def test_contains(self):
        a = Scope("t", "u", "s")
        self.assertTrue(a.contains(Scope("t", "u", "s")))
        self.assertFalse(a.contains(Scope("t", "u", "other")))


class TestDecay(unittest.TestCase):
    def test_half_life_exponential(self):
        d = Decay("exponential", 100.0, 0.0)
        self.assertAlmostEqual(d.score(100.0), 0.5, places=6)

    def test_half_life_score_helper(self):
        self.assertAlmostEqual(half_life_score(2), 0.25, places=6)

    def test_power_decays_slower(self):
        exp = Decay("exponential", 100.0, 0.0).score(1000.0)
        pow_ = Decay("power", 100.0, 0.0).score(1000.0)
        self.assertGreater(pow_, exp)

    def test_step_cliff(self):
        d = Decay("step", 100.0, 0.0)
        self.assertEqual(d.score(99.0), 1.0)
        self.assertEqual(d.score(101.0), 0.0)

    def test_none_always_one(self):
        self.assertEqual(Decay("none").score(10 ** 9), 1.0)

    def test_floor_applies(self):
        d = Decay("exponential", 1.0, 0.3)
        self.assertEqual(d.score(10 ** 6), 0.3)

    def test_negative_age_clamped(self):
        d = Decay("exponential", 100.0, 0.0)
        self.assertEqual(d.score(-500.0), 1.0)

    def test_bad_kind(self):
        with self.assertRaises(ContractError):
            Decay("weird")

    def test_bad_half_life(self):
        with self.assertRaises(ContractError):
            Decay("exponential", 0)
        with self.assertRaises(ContractError):
            Decay("exponential", "1d")

    def test_presets_load(self):
        for name in ("fast", "normal", "slow", "preference", "policy",
                     "pinned"):
            self.assertGreater(Decay.preset(name).half_life_seconds, 0)

    def test_preset_unknown(self):
        with self.assertRaises(ContractError):
            Decay.preset("nope")


class TestClaimKey(unittest.TestCase):
    def test_normalize_accepts_variants(self):
        for raw in ("Deploy Window", "deploy-window", "deploy.window",
                    "DEPLOY.WINDOW"):
            self.assertEqual(normalize_key(raw), "deploy.window")

    def test_single_segment_rejected(self):
        # 单段 key 是标签不是事实，仲裁它会互相顶掉
        with self.assertRaises(ContractError):
            normalize_key("note")

    def test_empty_rejected(self):
        with self.assertRaises(ContractError):
            normalize_key("   ")

    def test_garbage_rejected(self):
        with self.assertRaises(ContractError):
            normalize_key("!!!")

    def test_too_long_rejected(self):
        with self.assertRaises(ContractError):
            normalize_key("a.b" + "c" * 200)

    def test_digest_differs_by_scope(self):
        a = ClaimKey(Scope("t", "u1", "s"), "x.y")
        b = ClaimKey(Scope("t", "u2", "s"), "x.y")
        self.assertNotEqual(a.digest, b.digest)


class TestClaim(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("t", "u", "s")

    def test_confidence_bounds(self):
        with self.assertRaises(ContractError):
            _claim(self.scope, "a.b", 1, conf=1.5)

    def test_status_validated(self):
        with self.assertRaises(ContractError):
            Claim(key=ClaimKey(self.scope, "a.b"), value=1, status="weird")

    def test_contradicts(self):
        a = _claim(self.scope, "a.b", "x")
        b = _claim(self.scope, "a.b", "y")
        c = _claim(self.scope, "a.b", "x")
        self.assertTrue(a.contradicts(b))
        self.assertFalse(a.contradicts(c))

    def test_int_and_bool_not_equal(self):
        # Python 里 1 == True，但语义不同，必须判为互斥
        a = _claim(self.scope, "a.b", 1)
        b = _claim(self.scope, "a.b", True)
        self.assertTrue(a.contradicts(b))

    def test_dict_order_irrelevant(self):
        a = _claim(self.scope, "a.b", {"x": 1, "y": 2})
        b = _claim(self.scope, "a.b", {"y": 2, "x": 1})
        self.assertFalse(a.contradicts(b))

    def test_roundtrip(self):
        a = _claim(self.scope, "a.b", {"k": [1, 2]})
        self.assertEqual(Claim.from_dict(a.to_dict()).to_dict(), a.to_dict())


class TestClaimSetMerge(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("t", "u", "s")

    def test_same_value_unions_evidence(self):
        a = _claim(self.scope, "a.b", "x")
        a.evidence = ["at_1"]
        b = _claim(self.scope, "a.b", "x")
        b.evidence = ["at_2"]
        merged = ClaimSet([a]).merge(ClaimSet([b]))
        self.assertEqual(len(merged.active()), 1)
        self.assertEqual(sorted(merged.active()[0].evidence), ["at_1", "at_2"])

    def test_conflict_keeps_history(self):
        a = _claim(self.scope, "a.b", "x")
        b = _claim(self.scope, "a.b", "y", conf=0.9)
        merged = ClaimSet([a]).merge(ClaimSet([b]))
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged.active()[0].value, "y")
        self.assertEqual(len(merged.by_key()), 1)

    def test_higher_confidence_wins(self):
        a = _claim(self.scope, "a.b", "x", conf=0.9)
        b = _claim(self.scope, "a.b", "y", conf=0.5)
        merged = ClaimSet([a]).merge(ClaimSet([b]))
        self.assertEqual(merged.active()[0].value, "x")

    def test_raise_mode(self):
        a = _claim(self.scope, "a.b", "x")
        b = _claim(self.scope, "a.b", "y")
        with self.assertRaises(ClaimConflict):
            ClaimSet([a]).merge(ClaimSet([b]), on_conflict="raise")

    def test_last_wins_mode(self):
        a = _claim(self.scope, "a.b", "x", conf=0.9)
        b = _claim(self.scope, "a.b", "y", conf=0.1)
        merged = ClaimSet([a]).merge(ClaimSet([b]), on_conflict="last_wins")
        self.assertEqual(merged.active()[0].value, "y")

    def test_different_scope_never_merged(self):
        a = _claim(Scope("t", "u1", "s"), "a.b", "x")
        b = _claim(Scope("t", "u2", "s"), "a.b", "y")
        merged = ClaimSet([a]).merge(ClaimSet([b]))
        self.assertEqual(len(merged.active()), 2)

    def test_diff(self):
        a = ClaimSet([_claim(self.scope, "a.b", "x")])
        b = ClaimSet([_claim(self.scope, "a.b", "y"),
                      _claim(self.scope, "c.d", "z")])
        added, removed, changed = a.diff(b)
        self.assertEqual(len(added), 1)
        self.assertEqual(len(removed), 0)
        self.assertEqual(len(changed), 1)

    def test_bad_mode(self):
        with self.assertRaises(ContractError):
            ClaimSet().merge(ClaimSet(), on_conflict="nope")


class TestAtom(unittest.TestCase):
    def test_same_content_same_id(self):
        s = Scope("t", "u", "s")
        a = make_atom(s, "hello", iso_now())
        b = make_atom(s, "hello", iso_now())
        self.assertEqual(a.id, b.id)

    def test_same_text_different_time_different_id(self):
        # 同一句话在不同时间说了两次，是两条记忆。
        # 时间不进 digest 的话第二次会被 INSERT OR IGNORE 静默丢弃。
        s = Scope("t", "u", "s")
        a = make_atom(s, "hello", "2026-01-01T00:00:00Z")
        b = make_atom(s, "hello", "2026-01-02T00:00:00Z")
        self.assertNotEqual(a.id, b.id)

    def test_different_scope_different_id(self):
        a = make_atom(Scope("t", "u1", "s"), "hello", iso_now())
        b = make_atom(Scope("t", "u2", "s"), "hello", iso_now())
        self.assertNotEqual(a.id, b.id)

    def test_bad_kind(self):
        with self.assertRaises(ContractError):
            Atom(id="", scope=Scope("t", "u", "s"), kind="weird", text="x",
                 created_at=iso_now())

    def test_text_must_be_str(self):
        with self.assertRaises(ContractError):
            Atom(id="", scope=Scope("t", "u", "s"), kind="message",
                 text={"a": 1}, created_at=iso_now())

    def test_tombstone_keeps_digest(self):
        a = make_atom(Scope("t", "u", "s"), "secret", iso_now())
        t = a.tombstone()
        self.assertEqual(t.text, "")
        self.assertEqual(t.digest, a.digest)
        self.assertTrue(t.is_tombstoned)

    def test_tokens_estimate_positive(self):
        a = make_atom(Scope("t", "u", "s"), "中" * 100, iso_now())
        self.assertGreater(a.approx_tokens(), 10)

    def test_unique_atoms(self):
        s = Scope("t", "u", "s")
        a = make_atom(s, "x", iso_now())
        self.assertEqual(len(unique_atoms([a, a])), 1)


class TestReceipt(unittest.TestCase):
    def test_digest_changes_with_effect(self):
        r1 = Receipt(seq=1, action=ReceiptAction.APPEND, scope_key="k",
                     created_at=iso_now(), effect={"atoms_added": 1})
        r2 = Receipt(seq=1, action=ReceiptAction.APPEND, scope_key="k",
                     created_at=r1.created_at, effect={"atoms_added": 2})
        self.assertNotEqual(r1.digest, r2.digest)

    def test_verify(self):
        r = Receipt(seq=1, action=ReceiptAction.APPEND, scope_key="k",
                    created_at=iso_now())
        self.assertTrue(r.verify())

    def test_bad_action(self):
        with self.assertRaises(ContractError):
            Receipt(seq=1, action="weird", scope_key="k", created_at=iso_now())

    def test_roundtrip(self):
        r = Receipt(seq=3, action=ReceiptAction.EXTRACT, scope_key="k",
                    created_at=iso_now(), effect={"claims_added": 2},
                    detail={"x": 1})
        self.assertEqual(Receipt.from_dict(r.to_dict()).digest, r.digest)

    def test_created_at_in_digest(self):
        base = dict(seq=1, action=ReceiptAction.APPEND, scope_key="k")
        a = Receipt(created_at="2026-01-01T00:00:00Z", **base)
        b = Receipt(created_at="2026-01-02T00:00:00Z", **base)
        self.assertNotEqual(a.digest, b.digest)


if __name__ == "__main__":
    unittest.main()
