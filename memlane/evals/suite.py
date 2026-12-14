"""回放评测套件。

一个 case 就是"喂一批对话 + 问几个问题 + 断言答案"。

    {
      "name": "deploy-window-change",
      "scope": "acme/alice/eng",
      "turns": [
        {"text": "部署只在周四。", "role": "user"},
        {"text": "改一下，部署改到周二吧。", "role": "user"}
      ],
      "expect_claims": [{"key": "deploy.window", "value": "tuesday"}],
      "expect_absent": ["thursday"],
      "expect_recall": ["周二", "部署"]
    }

三个断言维度刻意分开：

- ``expect_claims``：结构化事实是否正确（最重要）
- ``expect_absent``：**旧值不能出现在 current 里**（防止"两条都记着"）
- ``expect_recall``：上下文里能不能捞到（检索链路是否通）

``expect_absent`` 常被忽略，但它才是真正的回归保护：
取代逻辑坏掉时，expect_claims 依然能过，只有它能抓到。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from ..contract.claim import ClaimKey
from ..contract.errors import ContractError
from ..contract.scope import Scope


@dataclass
class EvalCase:
    name: str
    scope: str
    turns: List[Dict[str, Any]] = field(default_factory=list)
    expect_claims: List[Dict[str, Any]] = field(default_factory=list)
    expect_absent: List[str] = field(default_factory=list)
    expect_recall: List[str] = field(default_factory=list)
    notes: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvalCase":
        if "name" not in data or "scope" not in data:
            raise ContractError("case 缺少 name/scope 字段")
        return cls(
            name=str(data["name"]), scope=str(data["scope"]),
            turns=list(data.get("turns") or []),
            expect_claims=list(data.get("expect_claims") or []),
            expect_absent=list(data.get("expect_absent") or []),
            expect_recall=list(data.get("expect_recall") or []),
            notes=str(data.get("notes", "")))


@dataclass
class EvalResult:
    case: str
    passed: bool
    checks: List[Dict[str, Any]] = field(default_factory=list)
    detail: str = ""

    def line(self) -> str:
        mark = "PASS" if self.passed else "FAIL"
        failed = [c for c in self.checks if not c["ok"]]
        extra = ""
        if failed:
            extra = " ← " + failed[0]["what"] + ": " + str(
                failed[0].get("got"))[:60]
        return "%-34s %s%s" % (self.case, mark, extra)


def load_cases(path: str) -> List[EvalCase]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    items = data.get("cases") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ContractError("评测文件必须是数组，或 {'cases': [...]}")
    return [EvalCase.from_dict(d) for d in items]


def run_case(engine: Any, case: EvalCase) -> EvalResult:
    scope = Scope.parse(case.scope)
    res = EvalResult(case=case.name, passed=True)

    # 幂等键必须带 scope，否则同一个 case 名在不同 scope 下重跑会被判成
    # 「重复提交」直接跳过写入 —— 表现出来就是所有 claim 都是 None。
    # 这是 suite 层最容易踩的一脚：写入静默不生效，断言全红，日志干净。
    idem_base = "%s#%s" % (case.name, scope.key)

    for i, turn in enumerate(case.turns):
        engine.remember(str(turn.get("text", "")), scope=scope,
                        role=str(turn.get("role", "user")),
                        idempotency_key="%s#t%d" % (idem_base, i),
                        actor="eval")

    for spec in case.expect_claims:
        key = str(spec.get("key", ""))
        want = spec.get("value")
        cur = engine.claims.current(ClaimKey(scope, key))
        got = cur.value if cur else None
        ok = got == want
        res.checks.append({"what": "claim %s" % key, "ok": ok,
                           "want": want, "got": got})
        res.passed = res.passed and ok

    if case.expect_absent:
        active = engine.claims.list_current(scope, limit=500)
        values = {str(c.value) for c in active}
        for bad in case.expect_absent:
            ok = bad not in values
            res.checks.append({"what": "旧值 %s 不应在 current 中" % bad,
                               "ok": ok, "got": sorted(values)[:6]})
            res.passed = res.passed and ok

    if case.expect_recall:
        q = " ".join(case.expect_recall)
        r = engine.recall(q, scope=scope, budget_tokens=800)
        blob = " ".join(i.text for i in r.items)
        claim_blob = " ".join(str(c.get("value")) for c in r.claims)
        for token in case.expect_recall:
            ok = (token in blob) or (token in claim_blob)
            res.checks.append({"what": "召回包含 %s" % token, "ok": ok,
                               "got": blob[:60]})
            res.passed = res.passed and ok
    return res


def run_suite(engine: Any, cases: Sequence[EvalCase],
              verbose: bool = False,
              nonce: str = "") -> List[EvalResult]:
    """跑一整套用例。

    ``nonce`` 用来给每个用例的 scope 加一次性后缀。

    ⚠️ 这个参数是踩出来的：早期直接跑 ``eval-cases.json`` 两遍，第二遍
    全部失败 —— 因为第一遍的 claim 还躺在库里，``db-choice`` 读到
    current 是 ``mysql``（第一句立的），``supersede-chain`` 读到
    ``wednesday``。评测用例的 scope 是写死在文件里的，天然不幂等。

    两种解法：① 每次用临时库；② 每次给 scope 加 nonce。
    选了 ②，因为 ① 会把"同一库跨作用域隔离"这条也一起测掉。
    默认 nonce 用当前时间戳，调用方可传固定值做可复现评测。
    """
    ns = nonce or ("%d" % int(time.time() * 1000))
    out: List[EvalResult] = []
    for c in cases:
        try:
            scoped = EvalCase(
                name=c.name,
                scope="%s/%s-%s" % (c.scope.split("/")[0], ns, c.name),
                turns=c.turns, expect_claims=c.expect_claims,
                expect_absent=c.expect_absent, expect_recall=c.expect_recall,
                notes=c.notes)
            out.append(run_case(engine, scoped))
        except Exception as exc:                # noqa: BLE001
            out.append(EvalResult(case=c.name, passed=False,
                                  detail="异常：%s" % exc))
    return out


def suite_summary(results: Sequence[EvalResult]) -> str:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    if total == 0:
        return "没有用例"
    return "%d/%d 通过（%.0f%%）" % (passed, total, 100.0 * passed / total)
