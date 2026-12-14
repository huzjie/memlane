"""自检组：index（index）。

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


def check_index(engine: Any, ns: _NS) -> List[CheckResult]:
    from ...store.search import jaccard, shingle, tokenize
    out = [
        CheckResult("索引：中文按 bigram 切分", "部署" in tokenize("部署窗口定在周四"),
                    str(tokenize("部署窗口定在周四")[:5]), ""),
        CheckResult("索引：英文小写且丢停用词",
                    tokenize("Use PostgreSQL") == ["use", "postgresql"],
                    str(tokenize("Use PostgreSQL")), ""),
    ]
    s1 = shingle("部署只在周四，不要周一动生产")
    s3 = shingle("今天天气不错")
    out.append(CheckResult(
        "索引：相似度对相同文本为 1、对无关文本 < 0.3",
        abs(jaccard(s1, s1) - 1.0) < 1e-9 and jaccard(s1, s3) < 0.3,
        "%.2f / %.2f" % (jaccard(s1, s1), jaccard(s1, s3)), ""))
    size = engine.index.size()
    out.append(CheckResult(
        "索引：倒排表非空", size["postings"] > 0,
        "terms=%d docs=%d" % (size["terms"], size["docs"]), ""))
    return out


# --------------------------------------------------------------------------
# 9. 幂等
# --------------------------------------------------------------------------
