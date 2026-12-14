"""词法索引。

记忆检索的第一层永远是词法（BM25 家族），不是向量。四个理由：

1. **可解释**：能说清"命中了哪些词"，用户才敢信
2. **零依赖**：不需要 embedding 服务，离线可跑
3. **对专名强**：`PostgreSQL`、`deploy.window` 这类词，向量反而不准
4. **成本**：一条记忆几十 token，向量化的固定开销比词法大

SQLite 自带 FTS5，但它对中文需要分词器（默认 unicode61 把整句当一个词）。
所以这里自己做**字符 bigram 倒排**：

- 中文按相邻两字切：``部署窗口`` → ``部署``/``署窗``/``窗口``
- 英文按单词切并小写，长度 >= 2
- 数字/标识符整体保留

bigram 的召回率接近分词，不需要词典，跨领域不用调参。
代价是索引比词表大 2 倍左右 —— 对几千条记忆完全可接受。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..contract.canon import stable_hash_uint32
from ..contract.scope import Scope
from .db import Database

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_WORD = re.compile(r"[a-z0-9][a-z0-9_.\-]*[a-z0-9]|[a-z0-9]")

# 极短的高频词不进索引，否则"的/了/是"撑爆倒排表
_STOP = frozenset(
    "的 了 是 在 我 有 和 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 "
    "没有 看 好 自己 这 那 它 他 她 们 与 或 及 等 但 而 被 把 让 从 对 "
    "the a an is are was were be been to of in on at for and or not".split())


def normalize_text(text: str) -> str:
    """NFKC + 小写 + 空白折叠。

    NFKC 不能省：中文输入法常打出全角标点与全角字母，
    ``ＰＧ`` 与 ``PG`` 不做归一就是两个词。
    """
    s = unicodedata.normalize("NFKC", text or "")
    s = s.lower()
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def tokenize(text: str) -> List[str]:
    """切词。返回保序的词项列表（允许重复，供 BM25 算 tf）。"""
    s = normalize_text(text)
    out: List[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if _CJK.match(ch):
            # 连续汉字段整体取出，再切 bigram
            j = i
            while j < n and _CJK.match(s[j]):
                j += 1
            seg = s[i:j]
            if len(seg) == 1:
                out.append(seg)
            else:
                for k in range(len(seg) - 1):
                    out.append(seg[k:k + 2])
            i = j
        else:
            m = _WORD.match(s, i)
            if m:
                w = m.group(0)
                if len(w) >= 2 and w not in _STOP:
                    out.append(w)
                i = m.end()
            else:
                i += 1
    return out


class LexicalIndex:
    """倒排索引 + BM25。

    索引存在 SQLite 里而不是内存 dict：进程重启后不用重建，
    而重建几千条记忆的索引要几百毫秒，每次冷启动都等不起。
    """

    K1 = 1.2
    B = 0.75

    def __init__(self, db: Database) -> None:
        self.db = db
        self._ensure()

    def _ensure(self) -> None:
        with self.db.tx() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS postings ("
                " term TEXT NOT NULL, atom_id TEXT NOT NULL, "
                " tf INTEGER NOT NULL, PRIMARY KEY (term, atom_id))")
            c.execute("CREATE INDEX IF NOT EXISTS ix_post_term ON postings(term)")
            c.execute(
                "CREATE TABLE IF NOT EXISTS docstats ("
                " atom_id TEXT PRIMARY KEY, scope_key TEXT NOT NULL, "
                " len INTEGER NOT NULL)")
            c.execute("CREATE INDEX IF NOT EXISTS ix_docstats_scope "
                      "ON docstats(scope_key)")

    # -- 建索引 -------------------------------------------------------
    def index(self, atom_id: str, scope: Scope, text: str) -> None:
        terms = tokenize(text)
        tf: Dict[str, int] = {}
        for t in terms:
            tf[t] = tf.get(t, 0) + 1
        with self.db.tx() as c:
            c.execute("DELETE FROM postings WHERE atom_id=?", (atom_id,))
            c.executemany(
                "INSERT OR REPLACE INTO postings (term, atom_id, tf) "
                "VALUES (?,?,?)", [(t, atom_id, n) for t, n in tf.items()])
            c.execute(
                "INSERT OR REPLACE INTO docstats (atom_id, scope_key, len) "
                "VALUES (?,?,?)", (atom_id, scope.key, max(1, len(terms))))

    def index_many(self, rows: Iterable[Tuple[str, Scope, str]]) -> int:
        n = 0
        for atom_id, scope, text in rows:
            self.index(atom_id, scope, text)
            n += 1
        return n

    def remove(self, atom_id: str) -> None:
        with self.db.tx() as c:
            c.execute("DELETE FROM postings WHERE atom_id=?", (atom_id,))
            c.execute("DELETE FROM docstats WHERE atom_id=?", (atom_id,))

    # -- 检索 ---------------------------------------------------------
    def stats(self, scope_key: str) -> Tuple[int, float]:
        row = self.db.one(
            "SELECT COUNT(*) AS n, COALESCE(AVG(len),1) AS avg FROM docstats "
            "WHERE scope_key=?", (scope_key,))
        if not row:
            return 0, 1.0
        return int(row["n"]), float(row["avg"] or 1.0)

    def search(self, scope: Scope, query: str, limit: int = 50,
               min_score: float = 0.0) -> List[Tuple[str, float, List[str]]]:
        """返回 [(atom_id, score, 命中词)]，按分数降序。

        只统计"出现在 query 里"的词项（自然就是 query 的词项），
        不做 IDF 为零的剪枝 —— 只有一个文档时 IDF 趋 0，
        剪掉会导致单条库里永远检索不到东西。
        """
        q_terms = [t for t in set(tokenize(query))]
        if not q_terms:
            return []
        n_docs, avg_len = self.stats(scope.key)
        if n_docs == 0:
            return []
        marks = ", ".join("?" * len(q_terms))
        rows = self.db.query(
            "SELECT p.term AS term, p.atom_id AS atom_id, p.tf AS tf, "
            "d.len AS dlen FROM postings p "
            "JOIN docstats d ON d.atom_id=p.atom_id "
            "WHERE d.scope_key=? AND p.term IN (%s)" % marks,
            [scope.key] + q_terms)
        if not rows:
            return []
        # 每个词的文档频次
        df: Dict[str, int] = {}
        for r in rows:
            df[r["term"]] = df.get(r["term"], 0) + 1
        scores: Dict[str, float] = {}
        hits: Dict[str, Set[str]] = {}
        for r in rows:
            term, aid, tf, dlen = r["term"], r["atom_id"], int(r["tf"]), int(r["dlen"])
            idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf + self.K1 * (1 - self.B + self.B * dlen / max(avg_len, 1e-6))
            scores[aid] = scores.get(aid, 0.0) + idf * (tf * (self.K1 + 1)) / denom
            hits.setdefault(aid, set()).add(term)
        # 归一化到 [0,1]：用 query 词数做上界，避免"分高"含义随库大小漂移
        denom_norm = max(1.0, float(len(q_terms)))
        out: List[Tuple[str, float, List[str]]] = []
        for aid, sc in scores.items():
            norm = sc / (sc + denom_norm) if sc > 0 else 0.0
            if norm >= min_score:
                out.append((aid, norm, sorted(hits[aid])))
        out.sort(key=lambda x: (-x[1], x[0]))
        return out[:limit]

    def similar_terms(self, term: str, limit: int = 5) -> List[Tuple[str, int]]:
        """找一个词的近似词（前缀相同），用于"是不是打错了"提示。"""
        t = normalize_text(term)
        if not t:
            return []
        prefix = t[0] if _CJK.match(t[0]) else t[:2]
        rows = self.db.query(
            "SELECT term, COUNT(*) AS n FROM postings WHERE term LIKE ? "
            "GROUP BY term ORDER BY n DESC LIMIT ?",
            (prefix + "%", int(limit)))
        return [(r["term"], int(r["n"])) for r in rows]

    def rebuild(self, atoms: Iterable[Tuple[str, Scope, str]]) -> int:
        with self.db.tx() as c:
            c.execute("DELETE FROM postings")
            c.execute("DELETE FROM docstats")
        return self.index_many(atoms)

    def size(self) -> Dict[str, int]:
        return {
            "postings": int(self.db.scalar(
                "SELECT COUNT(*) FROM postings", default=0)),
            "terms": int(self.db.scalar(
                "SELECT COUNT(DISTINCT term) FROM postings", default=0)),
            "docs": int(self.db.scalar(
                "SELECT COUNT(*) FROM docstats", default=0)),
        }


def shingle(text: str, n: int = 3) -> Set[str]:
    """字符 n-gram 集合，用于近似重复检测。

    用集合而不是列表：重复检测只关心"有没有出现过"，
    顺序即内容，顺序不同就是不同文本。
    """
    s = normalize_text(text)
    if len(s) <= n:
        return {s} if s else set()
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0
