"""Engine —— 把全部零件装配起来，对外只暴露一个对象。

为什么要有这一层：如果让 CLI 和桥接各自 new 一堆 store，两边的
初始化顺序、迁移时机、索引重建策略就会分叉，最后一定出现
"CLI 里正常、桥接里报错"的局面。所以只留一个装配点。

初始化顺序（不能换）：

1. 开库 → 迁移（必须先于任何读写）
2. 建索引表（LexicalIndex 自己在构造里 ensure）
3. 校验链（可选，慢，默认关）
4. 建 store 与 writer/reader

第 3 步默认关的原因是：``verify_on_open`` 在几十万行的库上要几秒，
每次 CLI 启动都等不起。改成 ``memlane ledger verify`` 显式跑。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from ..contract.errors import ContractError, MemlaneError
from ..contract.recall import RecallQuery, RecallResult
from ..contract.scope import Scope
from ..ledger.chain import ChainVerifier, ChainReport
from ..ledger.journal import Journal
from ..store.atoms import AtomStore
from ..store.claims import ClaimStore
from ..store.db import Database, connect
from ..store.migrate import MigrationReport, run_migrations, verify_schema
from ..store.receipts import ReceiptStore
from ..store.search import LexicalIndex
from .config import RuntimeConfig, load_config
from .gc import GarbageCollector
from .read import Reader
from .session import Session
from .write import WriteOutcome, Writer

# 自检回调注册表。
#
# 为什么不用直接 import：``runtime → evals`` 是反向依赖（自检层应该是
# 上层），一旦真的 import 了，生产包就必须带上自检代码，而且自检里
# 任何异常都能拖垮正常写入路径。改成"自检层启动时把函数塞进来"，
# 依赖方向就正过来了：evals 知道 runtime，runtime 不知道 evals。
DOCTOR_REGISTRY: List[Any] = []


@dataclass
class BootReport:
    migration: MigrationReport
    missing_tables: List[str]
    journal_ok: Optional[bool] = None
    notes: List[str] = None

    def __post_init__(self) -> None:
        if self.notes is None:
            self.notes = []

    def summary(self) -> str:
        bits = [self.migration.summary()]
        if self.missing_tables:
            bits.append("缺少表：%s" % ", ".join(self.missing_tables))
        if self.journal_ok is False:
            bits.append("账本链校验失败")
        return "；".join(bits)


class Engine:
    """对外唯一入口。"""

    def __init__(self, cfg: RuntimeConfig, db: Database,
                 boot: BootReport) -> None:
        self.cfg = cfg
        self.db = db
        self.boot = boot
        self.atoms = AtomStore(db)
        self.claims = ClaimStore(db)
        self.receipts = ReceiptStore(db)
        self.index = LexicalIndex(db)
        self.journal = Journal(cfg.journal_path)
        self.writer = Writer(cfg, db, self.atoms, self.claims, self.receipts,
                             self.journal, self.index)
        self.reader = Reader(cfg, db, self.atoms, self.claims, self.index)
        self.gc = GarbageCollector(cfg, db, self.atoms)

    # -- 构造 ---------------------------------------------------------
    @classmethod
    def open(cls, config_path: Optional[str] = None,
             base_dir: Optional[str] = None,
             overrides: Optional[Dict[str, Any]] = None) -> "Engine":
        base = base_dir or os.getcwd()
        if config_path and os.path.exists(config_path):
            cfg = load_config(config_path)
        else:
            from .config import DEFAULT_CONFIG
            cfg = RuntimeConfig(**DEFAULT_CONFIG.__dict__)
        if overrides:
            for k, v in overrides.items():
                if hasattr(cfg, k):
                    setattr(cfg, k, v)
        cfg = cfg.resolve(base)
        problems = [p for p in cfg.validate()
                    if "gc_dry_run=false" not in p]
        if problems:
            raise ContractError("配置不合法：%s" % "；".join(problems))

        db = connect(cfg.db_path)
        mig = run_migrations(db)
        missing = verify_schema(db)
        boot = BootReport(migration=mig, missing_tables=missing)
        if missing:
            boot.notes.append("请删除库文件重新初始化，或检查写权限")
        if cfg.verify_on_open:
            v = ChainVerifier(Journal(cfg.journal_path)).verify()
            boot.journal_ok = v.ok
            boot.notes.append(v.summary())
        return cls(cfg, db, boot)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Engine":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- 便捷方法 -----------------------------------------------------
    def scope(self, tenant: str = "", subject: str = "",
              stream: str = "") -> Scope:
        return Scope(tenant or self.cfg.tenant,
                     subject or self.cfg.subject,
                     stream or self.cfg.stream)

    def remember(self, text: str, scope: Optional[Scope] = None,
                 **kw: Any) -> WriteOutcome:
        return self.writer.remember(scope or self.scope(), text, **kw)

    def recall(self, text: str = "", scope: Optional[Scope] = None,
               **kw: Any) -> RecallResult:
        q = RecallQuery(scope=scope or self.scope(), text=text,
                        budget_tokens=kw.pop("budget_tokens",
                                             self.cfg.recall_budget),
                        limit=kw.pop("limit", self.cfg.recall_limit),
                        strategy=kw.pop("strategy", self.cfg.recall_strategy),
                        **kw)
        return self.reader.recall(q)

    def set_claim(self, key: str, value: Any, scope: Optional[Scope] = None,
                  **kw: Any) -> WriteOutcome:
        return self.writer.set_claim(scope or self.scope(), key, value, **kw)

    def session(self, scope: Optional[Scope] = None) -> Session:
        return Session(self.db, self.writer, scope or self.scope())

    def verify_ledger(self) -> ChainReport:
        return ChainVerifier(self.journal).verify()

    def stats(self) -> Dict[str, Any]:
        counts = self.claims.counts()
        idx = self.index.size()
        return {
            "atoms": self.atoms.count(),
            "tokens": self.atoms.total_tokens(),
            "claims": counts,
            "index": idx,
            "receipts": self.receipts.count(),
            "seq_head": self.receipts.head(),
            "scopes": len(self.atoms.scopes()),
            "db_path": self.cfg.db_path,
            "journal_path": self.cfg.journal_path,
            "journal_bytes": self.journal.size(),
            "schema_version": int(self.db.scalar(
                "PRAGMA user_version", default=0)),
        }

    # -- 健康检查 -----------------------------------------------------
    def doctor(self) -> List[Dict[str, Any]]:
        """一组真实断言。

        每条都是"会失败的具体条件"，不是"检查文件存在"。
        查文件存在的自检在 CI 里永远绿，功能早坏了。

        实现走**注入**而不是 import：``evals.checks`` 在导入时把自己的
        检查表注册进 ``DOCTOR_REGISTRY``，``Engine`` 只负责遍历回调。
        这样依赖方向保持 runtime ↛ evals —— 生产路径永远不知道
        自检层存在，自检层坏了也不会拖垮生产。
        """
        if not DOCTOR_REGISTRY:
            # 没装自检层就直接说清楚，而不是返回一个"全部通过"的空列表。
            # 空列表会让调用方误以为健康，这是最坏的失败方式。
            raise MemlaneError(
                "自检层未注册",
                hint="import memlane.evals.checks 之后才能跑 doctor"
                     "（CLI 已自动完成这一步）")
        out: List[Dict[str, Any]] = []
        for fn in DOCTOR_REGISTRY:
            out.extend(fn(self))
        return out
