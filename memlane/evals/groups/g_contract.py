"""自检组：contract（contract）。

由 ``memlane.evals.checks.run_doctor`` 依次调用。单独成文件是为了让
每个组能独立定位失败原因 —— 455 行挤在一个文件里时，出了问题要翻很久
才知道是哪一组。

改这里的检查时注意：每条 check 用 ``__doctor__`` 作 tenant，
且每次运行带唯一后缀。检查必须幂等，否则第二遍 doctor 会读到第一遍
留下的数据 —— 自检本身不幂等，是最容易骗过自己的一类 bug。
"""


from __future__ import annotations

from typing import Any

from ..checks import CheckResult
from ..checks import _NS


def check_contract(engine: Any, ns: _NS) -> List[CheckResult]:
    from ...contract.canon import canonical_json, stable_hash, stable_hash_uint32
    from ...contract.claim import ClaimSet, normalize_key
    from ...contract.decay import Decay
    from ...contract.errors import ContractError
    out: List[CheckResult] = []

    a = canonical_json({"b": 1, "a": "中"})
    out.append(CheckResult(
        "契约：规范 JSON 稳定（键序/中文/紧凑）",
        a == '{"a":"中","b":1}',
        a if a != '{"a":"中","b":1}' else "OK",
        "sort_keys + separators + ensure_ascii 三条缺一不可"))

    out.append(CheckResult(
        "契约：稳定哈希跨调用一致",
        stable_hash({"x": 1}) == stable_hash({"x": 1}), "OK", ""))

    h1 = stable_hash_uint32("记忆")
    out.append(CheckResult(
        "契约：分桶哈希不用内置 hash()",
        h1 == stable_hash_uint32("记忆") and 0 <= h1 < 2 ** 32,
        "OK", "内置 hash() 每进程随机化，跨进程分桶会漂"))

    s = Decay("exponential", 86400.0, 0.0).score(86400.0)
    out.append(CheckResult(
        "契约：指数衰减在半衰期处 = 0.5", abs(s - 0.5) < 1e-6,
        "score=%.6f" % s, ""))

    out.append(CheckResult(
        "契约：step 衰减过期后落到 floor",
        Decay("step", 10.0, 0.0).score(11) == 0.0, "OK", ""))

    keys = {normalize_key("Deploy Window"), normalize_key("deploy-window"),
            normalize_key("deploy.window")}
    out.append(CheckResult(
        "契约：claim key 三种写法归一为一", len(keys) == 1, str(keys),
        "否则仲裁失效，同义 key 会各自为政"))

    sc = ns.scope("merge")
    merged = ClaimSet([_mk(sc, "k.a", "v1", 0.6)]).merge(
        ClaimSet([_mk(sc, "k.a", "v2", 0.9)]))
    out.append(CheckResult(
        "契约：仲裁保留被取代的历史",
        len(merged) == 2 and len(merged.active()) == 1,
        "总 %d / 有效 %d" % (len(merged), len(merged.active())), ""))

    try:
        normalize_key("!!!")
        ok = False
    except ContractError:
        ok = True
    out.append(CheckResult("契约：非法 key 抛错而非静默通过", ok, "OK", ""))
    return out


def _mk(scope: Any, key: str, value: Any, conf: float) -> Any:
    from ...contract.claim import Claim, ClaimKey
    return Claim(key=ClaimKey(scope, key), value=value, confidence=conf)


# --------------------------------------------------------------------------
# 2. 存储层
# --------------------------------------------------------------------------
