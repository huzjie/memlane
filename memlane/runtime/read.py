"""召回路径。

打分公式（三项加权，权重之和为 1）：

    score = w_relevance * relevance
          + w_decay     * decay
          + w_claim     * claim_bonus

三项各自解决一个问题：

- **relevance**：这条和当前问题有多相关（BM25 归一到 [0,1]）
- **decay**：有多新（见 contract.decay）。**只影响排序，不影响是否返回**
- **claim_bonus**：这条是否承载了一条 current 事实。承载的优先，
  因为它们信息密度最高、最不容易误导

预算拼装用**三档降级**而不是一次性裁断：

1. 全量（原文）
2. 只留命中句所在的那句
3. 只留 80 字摘要

第一版我做的是"超预算就整条丢掉"，结果预算 1200 时只给 2 条，
用户以为系统里只有这点记忆。降级之后同样预算能放 8-10 条。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..contract.atom import Atom
from ..contract.claim import Claim
from ..contract.decay import Decay
from ..contract.errors import ContractError
from ..contract.recall import RecallItem, RecallQuery, RecallResult
from ..contract.scope import Scope
from ..contract.timeutil import seconds_between, iso_now
from ..store.atoms import AtomStore
from ..store.claims import ClaimStore
from ..store.db import Database
from ..store.search import LexicalIndex
from .config import RuntimeConfig

MIN_TAIL_CHARS = 24      # 降级到第三档时至少要留这么多字，否则没信息量
CLAIM_BOOST = 0.18

# 值 → 字面别名的反向表。
#
# 为什么需要：claim 的值是归一形（``thursday``），用户嘴里说的是
# ``周四``/``星期四``。检索时字面完全对不上，于是"我明明记了部署窗口
# 是周四，它却说没找到"。这不是检索算法的问题，是**归一化把字面弄丢了**。
# 所以归一形必须能反向展开回所有原写法 —— 归一化不是单向的。
_ALIAS = {
    "monday": ("周一", "星期一", "礼拜一"),
    "tuesday": ("周二", "星期二", "礼拜二"),
    "wednesday": ("周三", "星期三", "礼拜三"),
    "thursday": ("周四", "星期四", "礼拜四"),
    "friday": ("周五", "星期五", "礼拜五"),
    "saturday": ("周六", "星期六", "礼拜六"),
    "sunday": ("周日", "周天", "星期日", "星期天"),
    "postgresql": ("pg", "postgres", "pgsql"),
    "mysql": ("mysql",),
    "typescript": ("ts",),
    "javascript": ("js",),
    "python": ("py",),
}


def value_aliases(value: str) -> set:
    """一个归一值上的所有字面写法（含自身）。"""
    low = value.strip().lower()
    out = {low}
    for extra in _ALIAS.get(low, ()):
        out.add(extra)
    return out


class Reader:
    def __init__(self, cfg: RuntimeConfig, db: Database, atoms: AtomStore,
                 claims: ClaimStore, index: LexicalIndex) -> None:
        self.cfg = cfg
        self.db = db
        self.atoms = atoms
        self.claims = claims
        self.index = index

    # -- 主入口 -------------------------------------------------------
    def recall(self, query: RecallQuery) -> RecallResult:
        t0 = time.time()
        result = RecallResult(budget_tokens=query.budget_tokens,
                              strategy=query.strategy)
        now = iso_now()

        # 1) 事实层：current claim 直接进结果（不占"相关记录"的预算，
        #    因为它们短且价值最高；单独留 35% 预算给它们）
        active_claims: List[Claim] = self.claims.list_current(
            query.scope, limit=min(80, query.limit * 2))
        chosen_claims, claim_tokens = self._pick_claims(
            active_claims, query, now, int(query.budget_tokens * 0.35))
        result.claims = [{"key": c.key.key, "value": c.value,
                          "confidence": round(c.confidence, 3),
                          "updated_at": c.updated_at,
                          "atom_id": c.atom_id} for c in chosen_claims]
        result.tokens_used += claim_tokens

        # 2) 相关记录
        remaining = max(200, query.budget_tokens - result.tokens_used)
        ranked = self._rank(query, now)
        packed, dropped, used = self._pack(ranked, remaining, query, result)
        result.items = packed
        result.dropped = dropped
        result.tokens_used += used
        result.truncated = bool(dropped)
        result.elapsed_ms = (time.time() - t0) * 1000.0
        self._log(query, result)
        return result

    # -- 排序 ---------------------------------------------------------
    def _rank(self, q: RecallQuery, now: str
              ) -> List[Tuple[Atom, RecallItem]]:
        if q.strategy == "recency":
            pool = self.atoms.list_scope(q.scope, limit=max(q.limit * 4, 80),
                                         kinds=q.kinds or None)
            scored = [(a, 0.0, []) for a in pool]
        elif q.strategy == "claim_first":
            # 先拿承载 current claim 的 atom，再用词法补齐
            claim_atoms = {c.atom_id for c in
                           self.claims.list_current(q.scope, limit=200)}
            pool = self.atoms.list_scope(q.scope, limit=max(q.limit * 4, 80),
                                         kinds=q.kinds or None)
            scored = [(a, 1.0 if a.id in claim_atoms else 0.2, [])
                      for a in pool]
        else:
            if q.text.strip():
                hits = self.index.search(q.scope, q.text,
                                         limit=max(q.limit * 3, 60),
                                         min_score=q.min_score)
            else:
                hits = []
            if not hits:
                if q.text.strip():
                    # 有查询但词法一条都没命中，说明"库里确实没有相关的"。
                    # 早期实现这里退到"最近 20 条"，结果是问一个从没记过
                    # 的话题，也会返回一堆无关记忆 —— 模型拿它当上下文，
                    # 就开始胡说。空着比给错强。
                    return []
                # 无查询（开场加载）才退到时间序
                pool = self.atoms.list_scope(
                    q.scope, limit=max(q.limit * 2, 40),
                    kinds=q.kinds or None)
                scored = [(a, 0.15, []) for a in pool]
            else:
                by_id = self.atoms.get_many([h[0] for h in hits])
                scored = []
                for aid, score, terms in hits:
                    atom = by_id.get(aid)
                    if atom is None or atom.is_tombstoned:
                        continue
                    scored.append((atom, score, terms))

        # 时间窗过滤 + 打分
        out: List[Tuple[Atom, RecallItem]] = []
        for atom, relevance, terms in scored:
            if q.since and atom.created_at < q.since:
                continue
            if q.until and atom.created_at > q.until:
                continue
            if q.kinds and atom.kind not in q.kinds:
                continue
            if q.tags:
                mine = {t for t, _w in self.atoms.tags_of(atom.id)}
                if not mine & set(q.tags):
                    continue
            # 衰减配置的三级优先：
            #   ① atom 自带 meta.decay（单条记忆可以单独钉住/加速）
            #   ② 运行时配置 cfg.decay（全局默认）
            #   ③ 内置兜底（30 天指数）
            #
            # ⚠️ 这里踩过一个很隐蔽的坑：早期只写了 ①②之前的两级 ——
            # 也就是 atom meta 和硬编码 30 天，**完全没读 cfg.decay**。
            # 表现出来是"配置文件里改了衰减，排序一点没变"，
            # 而且不报错、不告警，只是配置静默失效。
            # 这种"读不到的配置项"是最难排查的一类 bug：
            # 用户以为改了，系统以为没改，两边都没错。
            meta_decay = (atom.meta or {}).get("decay")
            if meta_decay:
                decay_cfg = Decay.from_dict(meta_decay)
            elif getattr(self.cfg, "decay", None) is not None:
                decay_cfg = self.cfg.decay
            else:
                decay_cfg = Decay("exponential", 30 * 86400, 0.05)
            age = seconds_between(atom.created_at, now)
            d = decay_cfg.score(age)
            claim_bonus = 1.0 if self._has_current_claim(atom.id) else 0.0
            score = (self.cfg.w_relevance * relevance
                     + self.cfg.w_decay * d
                     + self.cfg.w_claim * claim_bonus)
            why = self._why(relevance, d, claim_bonus, terms, atom)
            item = RecallItem(
                atom_id=atom.id, text=atom.text, score=score,
                created_at=atom.created_at, kind=atom.kind, role=atom.role,
                why=why, decay=d, relevance=relevance,
                tokens=atom.approx_tokens())
            out.append((atom, item))

        if q.strategy == "hybrid" and not q.text.strip():
            # 无查询文本时纯按"新 + 有事实"排，避免 0 分全体并列
            out.sort(key=lambda x: (-x[1].score, -x[1].decay))
        else:
            out.sort(key=lambda x: (-x[1].score, x[0].created_at))
        return out

    def _has_current_claim(self, atom_id: str) -> bool:
        if not atom_id:
            return False
        row = self.db.one(
            "SELECT 1 FROM claims WHERE atom_id=? AND status='current' LIMIT 1",
            (atom_id,))
        return row is not None

    def _why(self, relevance: float, decay: float, claim: float,
             terms: Sequence[str], atom: Atom) -> str:
        bits = ["相关 %.2f" % relevance, "新鲜 %.2f" % decay]
        if claim:
            bits.append("承载当前事实")
        if terms:
            bits.append("命中 " + "/".join(list(terms)[:4]))
        return "，".join(bits)

    # -- 预算拼装 -----------------------------------------------------
    def _pack(self, ranked: List[Tuple[Atom, RecallItem]], budget: int,
              q: RecallQuery, result: RecallResult
              ) -> Tuple[List[RecallItem], List[Dict[str, Any]], int]:
        out: List[RecallItem] = []
        dropped: List[Dict[str, Any]] = []
        used = 0
        for atom, item in ranked:
            if len(out) >= q.limit:
                dropped.append({"atom_id": atom.id, "reason": "超出条数上限",
                                "score": round(item.score, 3)})
                continue
            text, tokens = self._fit(atom, budget - used, q.text)
            if tokens == 0:
                dropped.append({"atom_id": atom.id, "reason": "预算不足",
                                "score": round(item.score, 3),
                                "need_tokens": atom.approx_tokens()})
                continue
            if text != atom.text:
                item.why += "，已压缩"
            item.text = text
            item.tokens = tokens
            out.append(item)
            used += tokens
            if used >= budget:
                break
        return out, dropped, used

    def _fit(self, atom: Atom, remaining: int, query: str
             ) -> Tuple[str, int]:
        """三档降级：全文 → 命中句 → 截断。返回 (文本, 消耗 token)。

        ``remaining <= 0`` 时返回 ("", 0)，由调用方记为"预算不足"，
        而不是硬塞一条进去 —— 硬塞会让总 token 超出预算，
        上层按预算算的上下文窗口就会溢出。
        """
        if remaining <= MIN_TAIL_CHARS:
            return "", 0
        cpt = 1.6
        full_tokens = atom.approx_tokens(cpt)
        if full_tokens <= remaining:
            return atom.text, full_tokens
        # 第二档：只取命中句
        sentences = _split(atom.text)
        best = _best_sentence(sentences, query)
        if best:
            t = atom.approx_tokens(cpt) if False else max(
                1, int(len(best) / cpt) + 1)
            if t <= remaining:
                return best, t
        # 第三档：按剩余预算截断
        keep_chars = int(remaining * cpt) - 2
        if keep_chars < MIN_TAIL_CHARS:
            return "", 0
        cut = atom.text[:keep_chars].rstrip()
        return cut + "…", max(1, int(len(cut) / cpt) + 1)

    # -- 事实层拼装 ---------------------------------------------------
    def _pick_claims(self, claims: List[Claim], q: RecallQuery, now: str,
                     budget: int) -> Tuple[List[Claim], int]:
        """挑要随上下文一起给出的 current 事实。

        过滤规则的目标只有一个：**别把无关事实塞进上下文**。

        实测踩过的坑：问"部署 周四"，返回的第一行是 ``config.port = 8080``。
        原因是补足逻辑用了"最近 3 条"兜底，而"最近"跟问题无关。
        用户看到会认为"这系统开始乱答了"，进而不再信任任何一条。

        现在的规则：
        - 有查询文本：只保留 key/value 里真的出现查询词的
        - 查询词一个都没命中：**一条事实都不给**，只给相关记录。
          空着比给错强 —— 空着用户会追问，给错用户会记住错的
        - 无查询文本（开场加载）：按 updated_at 倒序给最近的
        """
        if not q.require_claims or not claims:
            return [], 0
        if q.text.strip():
            terms = {t for t in _terms(q.text) if len(t) >= 2}
            # 值的别名也要认：``deploy.window = thursday`` 与查询里的
            # "周四" 是同一个语义，但字面上毫无重叠。这种"字面-语义"缺口
            # 会让用户觉得"我明明记了它却答不上来"。
            # 不加向量检索的前提下，用一张小的值别名表补上。
            hit: List[Claim] = []
            for c in claims:
                blob = (c.key.key + " " + str(c.value)).lower()
                # 反向映射：值 → 所有能指向它的字面写法
                alias = value_aliases(str(c.value))
                if any(t in blob for t in terms) or (alias & terms):
                    hit.append(c)
            pool = hit
        else:
            pool = claims
        out: List[Claim] = []
        used = 0
        for c in pool:
            cost = max(4, (len(c.key.key) + len(str(c.value))) // 3 + 4)
            if used + cost > budget:
                break
            out.append(c)
            used += cost
        return out, used

    # -- 回溯 ---------------------------------------------------------
    def trace(self, atom_id: str) -> Dict[str, Any]:
        """一条记忆的完整来龙去脉。审计与"为什么它知道这个"的入口。"""
        atom = self.atoms.get(atom_id)
        if atom is None:
            return {"found": False, "atom_id": atom_id}
        claims = self.claims.by_atom(atom_id)
        return {
            "found": True,
            "atom": atom.to_dict(),
            "tags": self.atoms.tags_of(atom_id),
            "claims": [c.to_dict() for c in claims],
            "tombstoned": atom.is_tombstoned,
        }

    def history(self, scope: Scope, key: str) -> List[Dict[str, Any]]:
        from ..contract.claim import ClaimKey
        return [c.to_dict() for c in self.claims.history(ClaimKey(scope, key))]

    def _log(self, q: RecallQuery, r: RecallResult) -> None:
        """记录召回日志。失败静默 —— 日志不能影响主路径。"""
        try:
            import json
            with self.db.tx() as conn:
                conn.execute(
                    "INSERT INTO recall_log (created_at, scope_key, query, "
                    "strategy, items_json, used_tokens, budget) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (iso_now(), q.scope.key, q.text[:200], q.strategy,
                     json.dumps([i.atom_id for i in r.items]),
                     r.tokens_used, q.budget_tokens))
        except Exception:                       # noqa: BLE001
            pass


def _split(text: str) -> List[str]:
    import re
    return [s.strip() for s in re.split(r"(?<=[。！？!?；;\n])", text)
            if s.strip()]


def _terms(text: str) -> List[str]:
    """查询词。英文按空格切，中文补上 bigram。

    只按空格切会把"部署周四"当成一个词，而库里存的是"部署只在周四"，
    两者对不上 —— 必须补中文 bigram 才能命中。
    """
    import re
    low = text.lower()
    out = [t for t in re.split(r"[\s,，。;；]+", low) if t]
    for seg in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(seg) == 1:
            out.append(seg)
        else:
            out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return out


def _best_sentence(sentences: Sequence[str], query: str) -> str:
    if not sentences:
        return ""
    if not query.strip():
        return sentences[0] if sentences else ""
    terms = [t for t in set(query.lower().split()) if len(t) >= 2]
    if not terms:
        return sentences[0]
    best, best_n = "", -1
    for s in sentences:
        low = s.lower()
        n = sum(1 for t in terms if t in low)
        if n > best_n:
            best, best_n = s, n
    return best if best_n > 0 else sentences[0]
