"""写入路径。

``remember()`` 是一次完整写入：atom + 索引 + claim + 账本 + 回执。

幂等的实现方式：``idempotency_key`` 默认由"作用域 + 文本 + 时间"算出，
所以同一批数据重发两次，第二次命中 ``receipts.idem`` 直接返回第一次的结果。
但注意 —— 默认 key **包含时间**。这是刻意的：

- 用户真的重复说了同一句话（两次），是两条记忆，应该都留
- 网络重试发的同一个包，时间戳相同，应该只留一条

所以"同一句话不同时间"和"同一个请求"能被区分开。如果调用方想要
"同文本永远只留一条"，显式传 ``dedupe_text=True``，走 shingle 相似度。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

from ..compiler.extract import ExtractOptions, Extractor
from ..contract.atom import Atom, AtomKind, SourceRef, make_atom
from ..contract.canon import stable_hash
from ..contract.claim import Claim
from ..contract.errors import ContractError
from ..contract.receipt import Receipt, ReceiptAction
from ..contract.scope import Scope
from ..contract.timeutil import iso_now
from ..ledger.chain import entry_digest
from ..ledger.journal import Journal, JournalEntry
from ..store.atoms import AtomStore
from ..store.claims import ClaimStore
from ..store.db import Database
from ..store.receipts import ReceiptStore
from ..store.search import shingle, jaccard
from .config import RuntimeConfig


@dataclass
class WriteOutcome:
    """一次写入的结果。字段名与回执 effect 对齐，便于对照。"""

    atoms_added: int = 0
    atoms_duplicate: int = 0
    claims_added: int = 0
    claims_superseded: int = 0
    claims_touched: int = 0
    seq: int = 0
    replay: bool = False
    elapsed_ms: float = 0.0
    claims: List[Claim] = field(default_factory=list)
    journal_error: str = ""

    def summary(self) -> str:
        if self.replay:
            return "重复提交（幂等键已存在，seq=%d），未重复写入" % self.seq
        parts = ["新增 %d 条记录" % self.atoms_added]
        if self.atoms_duplicate:
            parts.append("跳过 %d 条重复" % self.atoms_duplicate)
        if self.claims_added:
            parts.append("新增 %d 条事实" % self.claims_added)
        if self.claims_superseded:
            parts.append("取代 %d 条旧事实" % self.claims_superseded)
        if self.claims_touched:
            parts.append("确认 %d 条已有事实" % self.claims_touched)
        s = "，".join(parts) + "（seq=%d，%.1fms）" % (self.seq, self.elapsed_ms)
        if self.journal_error:
            s += "；账本写入失败：%s" % self.journal_error
        return s

    def to_dict(self) -> Dict[str, Any]:
        return {
            "atoms_added": self.atoms_added,
            "atoms_duplicate": self.atoms_duplicate,
            "claims_added": self.claims_added,
            "claims_superseded": self.claims_superseded,
            "claims_touched": self.claims_touched,
            "seq": self.seq,
            "replay": self.replay,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "claims": [c.to_dict() for c in self.claims],
            "journal_error": self.journal_error,
        }


class Writer:
    def __init__(self, cfg: RuntimeConfig, db: Database, atoms: AtomStore,
                 claims: ClaimStore, receipts: ReceiptStore,
                 journal: Journal, index: Any) -> None:
        self.cfg = cfg
        self.db = db
        self.atoms = atoms
        self.claims = claims
        self.receipts = receipts
        self.journal = journal
        self.index = index
        self.extractor = Extractor(ExtractOptions(
            domain=cfg.extract_domain,
            min_confidence=cfg.min_confidence))

    # -- 主入口 -------------------------------------------------------
    def remember(self, scope: Scope, text: str, kind: str = AtomKind.MESSAGE,
                 role: str = "user", created_at: str = "",
                 source: Optional[SourceRef] = None,
                 meta: Optional[Dict[str, Any]] = None,
                 idempotency_key: str = "",
                 extract: Optional[bool] = None,
                 actor: str = "user") -> WriteOutcome:
        t0 = time.time()
        if not isinstance(text, str) or not text.strip():
            raise ContractError("text 不能为空",
                               hint="空文本不产生记忆；如果要记'用户什么都没说'，用 meta")
        stamp = created_at or iso_now()
        atom_kind = kind if kind in ("message", "tool_result", "document",
                                     "decision", "observation", "note") \
            else AtomKind.MESSAGE
        atom = make_atom(scope, text.strip(), stamp, kind=atom_kind,
                         role=role, source=source, meta=meta or {})
        # tokens 必须在写库前算好。
        # 以前留空让 store 存 0，结果 ``total_tokens()`` 恒为 0、
        # 指标里的"平均 token/条"永远是 0 —— 不是崩溃，是数据静默失真。
        atom.tokens = atom.approx_tokens()
        idem = idempotency_key or self._default_idem(scope, atom)

        # 幂等：已有同键回执，直接返回
        prior = self.receipts.by_idem(idem)
        if prior is not None:
            return WriteOutcome(
                seq=prior.seq, replay=True,
                claims=[],
                elapsed_ms=(time.time() - t0) * 1000.0)

        do_extract = self.cfg.auto_extract if extract is None else extract
        outcome = WriteOutcome()

        # 1) atom（事务）
        with self.db.tx() as conn:
            added = self.atoms.insert(atom, conn=conn)
            if added:
                outcome.atoms_added = 1
            else:
                outcome.atoms_duplicate = 1
            staged_claims: List[Claim] = []
            effects = {"claims_added": 0, "claims_superseded": 0,
                       "claims_touched": 0}
            if do_extract:
                recent = self.claims.list_current(scope, limit=20)
                staged_claims, _report = self.extractor.extract([atom],
                                                                recent=recent)
                for c in staged_claims:
                    eff = self.claims.upsert(c, conn=conn, stamp=stamp)
                    for k, v in eff.items():
                        effects[k] = effects.get(k, 0) + v
            outcome.claims_added = effects["claims_added"]
            outcome.claims_superseded = effects["claims_superseded"]
            outcome.claims_touched = effects["claims_touched"]
            outcome.claims = staged_claims

        # 2) 索引（不在事务里：索引可重建，失败不该回滚数据）
        if outcome.atoms_added:
            try:
                self.index.index(atom.id, scope, atom.text)
            except Exception:                   # noqa: BLE001
                pass

        # 3) 回执（拿 seq + 链头）
        receipt = Receipt(seq=0, action=ReceiptAction.APPEND
                          if do_extract else ReceiptAction.APPEND,
                          scope_key=scope.key, created_at=stamp,
                          idempotency_key=idem,
                          effect={"atoms_added": outcome.atoms_added,
                                  "atoms_duplicate": outcome.atoms_duplicate,
                                  **effects},
                          detail={"atom_id": atom.id,
                                  "chars": len(atom.text),
                                  "origin": (source.kind if source else "api")},
                          actor=actor)
        receipt = self.receipts.append(receipt)
        outcome.seq = receipt.seq

        # 4) 账本：必须带可重放数据
        try:
            self._append_journal(receipt, [atom], staged_claims)
        except Exception as exc:                # noqa: BLE001
            outcome.journal_error = str(exc)[:160]

        outcome.elapsed_ms = (time.time() - t0) * 1000.0
        return outcome

    def remember_many(self, scope: Scope, items: Sequence[Dict[str, Any]],
                      actor: str = "import") -> List[WriteOutcome]:
        """批量导入。逐条走 remember，共享同一个幂等键前缀。

        不做成一个大事务：一条数据坏了不该让整批失败。
        调用方拿到的 List 里每条都有自己的 outcome 与 seq。
        """
        out: List[WriteOutcome] = []
        for item in items:
            try:
                out.append(self.remember(
                    scope=scope,
                    text=str(item.get("text", "")),
                    kind=str(item.get("kind", "message")),
                    role=str(item.get("role", "user")),
                    created_at=str(item.get("created_at", "")),
                    source=SourceRef("import", str(item.get("ref", "")), ""),
                    meta=dict(item.get("meta") or {}),
                    idempotency_key=str(item.get("idem", "")),
                    actor=actor))
            except ContractError as exc:
                o = WriteOutcome()
                o.journal_error = "跳过：%s" % exc.message
                out.append(o)
        return out

    def set_claim(self, scope: Scope, key: str, value: Any,
                  confidence: float = 0.95, actor: str = "user") -> WriteOutcome:
        """直接写入一条事实（不经过文本抽取）。

        给"用户明确告诉我一件事"的场景用。confidence 默认 0.95：
        人直接说的是最可信的来源。
        """
        from ..contract.claim import ClaimKey
        from ..compiler.resolve import canonical_value, Lexicon
        t0 = time.time()
        ck = ClaimKey(scope, key)
        # 显式写入同样要过归一化。
        # 不做的话 ``set_claim('stack.database','pg')`` 与库里已有的
        # ``postgresql`` 被判为互斥 → 无意义地产生一代 superseded，
        # 世代比虚高，而且 current 里存的是未归一的值（``pg``），
        # 与抽取路径写入的值形态不一致，后续比较全乱。
        lex = Lexicon(db=self.db, tenant=scope.tenant)
        value = canonical_value(value, lex).value
        claim = Claim(key=ck, value=value, confidence=confidence,
                      created_at=iso_now(), note="显式写入（actor=%s）" % actor)
        outcome = WriteOutcome()
        with self.db.tx() as conn:
            eff = self.claims.upsert(claim, conn=conn)
        outcome.claims_added = eff["claims_added"]
        outcome.claims_superseded = eff["claims_superseded"]
        outcome.claims_touched = eff["claims_touched"]
        outcome.claims = [claim]
        receipt = self.receipts.append(Receipt(
            seq=0,
            action=ReceiptAction.SUPERSEDE if eff["claims_superseded"]
            else ReceiptAction.EXTRACT,
            scope_key=scope.key, created_at=iso_now(),
            idempotency_key=stable_hash([scope.key, key, value, iso_now()],
                                        salt="set"),
            effect=eff, detail={"key": ck.key, "value": value}, actor=actor))
        outcome.seq = receipt.seq
        try:
            self._append_journal(receipt, [], [claim])
        except Exception as exc:                # noqa: BLE001
            outcome.journal_error = str(exc)[:160]
        outcome.elapsed_ms = (time.time() - t0) * 1000.0
        return outcome

    # -- 内部 ---------------------------------------------------------
    def _default_idem(self, scope: Scope, atom: Atom) -> str:
        """默认幂等键 = 实例 + 作用域 + 文本 + 创建时间。

        含时间是有意的：同一句话不同时间是两条记忆（用户确实说了两次），
        同一个请求重发时间相同（网络重试）。

        **含 instance_id 是被迫的**：早期版本不含，结果用户在不同目录
        跑 ``memlane remember '同一句话'``（都是 ``default/alice`` 作用域、
        都是同一秒）会算出同一个键，第二次被判成"重复提交"而什么都没写。
        用户看到的是"我明明写了，它说已存在" —— 而且第二次的创建时间
        根本没机会进入指纹。加了实例前缀后，跨实例互不干扰。
        """
        return stable_hash(
            [self.cfg.instance_id, scope.key, atom.kind, atom.text,
             atom.created_at], salt="idem")

    def _append_journal(self, receipt: Receipt, atoms: Sequence[Atom],
                        claims: Sequence[Claim]) -> None:
        """写账本条目。seq 用回执的 seq 保证与库一致。"""
        head = self.journal.last()
        prev = (head.digest if head and head.ok else "") or (
            entry_digest(head) if head and head.ok else "")
        entry = JournalEntry(
            seq=receipt.seq, kind=receipt.action, ts=receipt.created_at,
            scope=receipt.scope_key, idem=receipt.idempotency_key,
            prev=prev,
            payload={"atoms": [a.to_dict() for a in atoms],
                     "claims": [c.to_dict() for c in claims]})
        entry.digest = entry_digest(entry)
        self.journal.append(entry)

    def similar_existing(self, scope: Scope, text: str,
                         threshold: float = 0.85,
                         limit: int = 200) -> Optional[Atom]:
        """找高度相似的已有记忆。用于 ``dedupe_text=True`` 与导入前体检。"""
        target = shingle(text)
        if not target:
            return None
        best: Optional[Atom] = None
        best_score = 0.0
        for atom in self.atoms.list_scope(scope, limit=limit):
            score = jaccard(target, shingle(atom.text))
            if score > best_score:
                best, best_score = atom, score
        return best if best_score >= threshold else None
