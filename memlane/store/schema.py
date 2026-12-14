"""表结构与迁移。

设计取舍：**不用 ORM、不用 JSON 列存结构化字段**。

JSON 列很方便，但代价是"按 value 精确比较"必须扫全表。claim 仲裁
每次写入都要问"这个 key 现在的值是什么"，那是热路径。所以：

- ``claims.value_json`` 存原文（保证无损往返）
- ``claims.value_digest`` 存规范哈希，带索引（保证比较是 O(log n)）

两者必须同源：只改一个不报错，但仲裁会判错。
所以写 claim 只有一个入口（``ClaimStore.upsert``），别处不许直接 insert。
"""

from __future__ import annotations

import sqlite3
from typing import Dict, List

SCHEMA_VERSION = 6

DDL_V1 = """
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS atoms (
    id          TEXT PRIMARY KEY,
    tenant      TEXT NOT NULL,
    subject     TEXT NOT NULL,
    stream      TEXT NOT NULL,
    scope_key   TEXT NOT NULL,
    kind        TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'user',
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    src_kind    TEXT NOT NULL DEFAULT '',
    src_ref     TEXT NOT NULL DEFAULT '',
    src_trace   TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'active',
    tokens      INTEGER NOT NULL DEFAULT 0,
    digest      TEXT NOT NULL,
    meta_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_atoms_scope_time ON atoms(scope_key, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_atoms_digest     ON atoms(digest);
CREATE INDEX IF NOT EXISTS ix_atoms_kind       ON atoms(scope_key, kind, status);

CREATE TABLE IF NOT EXISTS claims (
    id            TEXT PRIMARY KEY,
    tenant        TEXT NOT NULL,
    subject       TEXT NOT NULL,
    stream        TEXT NOT NULL,
    scope_key     TEXT NOT NULL,
    ckey          TEXT NOT NULL,
    value_json    TEXT NOT NULL,
    value_digest  TEXT NOT NULL,
    confidence    REAL NOT NULL DEFAULT 0.8,
    status        TEXT NOT NULL DEFAULT 'current',
    atom_id       TEXT NOT NULL DEFAULT '',
    supersedes    TEXT NOT NULL DEFAULT '',
    superseded_by TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    note          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_claims_key ON claims(scope_key, ckey, status);
CREATE INDEX IF NOT EXISTS ix_claims_atom ON claims(atom_id);

CREATE TABLE IF NOT EXISTS receipts (
    seq        INTEGER PRIMARY KEY,
    action     TEXT NOT NULL,
    scope_key  TEXT NOT NULL,
    created_at TEXT NOT NULL,
    idem       TEXT NOT NULL DEFAULT '',
    prev       TEXT NOT NULL DEFAULT '',
    effect_json TEXT NOT NULL DEFAULT '{}',
    detail_json TEXT NOT NULL DEFAULT '{}',
    actor      TEXT NOT NULL DEFAULT 'system',
    digest     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_receipts_idem ON receipts(idem);

CREATE TABLE IF NOT EXISTS tags (
    atom_id TEXT NOT NULL REFERENCES atoms(id) ON DELETE CASCADE,
    tag     TEXT NOT NULL,
    weight  REAL NOT NULL DEFAULT 1.0,
    PRIMARY KEY (atom_id, tag)
);
CREATE INDEX IF NOT EXISTS ix_tags_tag ON tags(tag);

CREATE TABLE IF NOT EXISTS leases (
    name       TEXT PRIMARY KEY,
    holder     TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    seq        INTEGER NOT NULL DEFAULT 0
);
"""

# v2：术语表（用户自定义词形归一，避免"部署/上线/release"识成三件事）
DDL_V2 = """
CREATE TABLE IF NOT EXISTS lexicon (
    tenant TEXT NOT NULL,
    term   TEXT NOT NULL,
    canon  TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    PRIMARY KEY (tenant, term)
);
CREATE INDEX IF NOT EXISTS ix_lexicon_canon ON lexicon(tenant, canon);
"""

# v3：召回反馈（谁被选中、谁被忽略、用户点了有用没用）
DDL_V3 = """
CREATE TABLE IF NOT EXISTS recall_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    scope_key  TEXT NOT NULL,
    query      TEXT NOT NULL,
    strategy   TEXT NOT NULL,
    items_json TEXT NOT NULL DEFAULT '[]',
    used_tokens INTEGER NOT NULL DEFAULT 0,
    budget     INTEGER NOT NULL DEFAULT 0,
    feedback   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_recall_scope ON recall_log(scope_key, created_at DESC);
"""

# v4：原子与 claim 的关联表（一条 atom 支持多条 claim，多对多）
#
# 为什么不用 claim.atom_id 单字段就够：一条消息里可能同时说出"用 PG"
# 和"部署周四"两件事。单字段只能指向一条 atom，但反过来一条 atom
# 导出多个 claim 是常态。用关联表才能回答"这条消息被提炼出了什么"。
DDL_V4 = """
CREATE TABLE IF NOT EXISTS atom_claims (
    atom_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    PRIMARY KEY (atom_id, claim_id)
);
CREATE INDEX IF NOT EXISTS ix_atom_claims_claim ON atom_claims(claim_id);
"""

# v5：删除标记表（被遗忘权的证明材料，与 atom 的 tombstone 分开）
DDL_V5 = """
CREATE TABLE IF NOT EXISTS forget_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    atom_id    TEXT NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    requested_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    digest     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_forget_atom ON forget_log(atom_id);
"""

# v6：倒排索引表。
#
# 这两个表以前由 LexicalIndex 在构造时自建，看着"更内聚"，
# 代价是 ``verify_schema`` 报缺表 —— 它是按 MIGRATIONS 的产物做校验的，
# 而索引表的生命周期不归迁移管。两套建表逻辑必然分叉（实际已发生：
# 迁移版本号说有 5 张表，实际 7 张，doctor 一直在误报）。
# 收进迁移体系，LexicalIndex 只保留 ``CREATE TABLE IF NOT EXISTS`` 兜底。
DDL_V6 = """
CREATE TABLE IF NOT EXISTS postings (
    term    TEXT NOT NULL,
    atom_id TEXT NOT NULL,
    tf      INTEGER NOT NULL,
    PRIMARY KEY (term, atom_id)
);
CREATE INDEX IF NOT EXISTS ix_post_term ON postings(term);
CREATE TABLE IF NOT EXISTS docstats (
    atom_id   TEXT PRIMARY KEY,
    scope_key TEXT NOT NULL,
    len       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_docstats_scope ON docstats(scope_key);
"""

MIGRATIONS: Dict[int, str] = {
    1: DDL_V1,
    2: DDL_V2,
    3: DDL_V3,
    4: DDL_V4,
    5: DDL_V5,
    6: DDL_V6,
}


def ddl_for(version: int) -> str:
    if version not in MIGRATIONS:
        raise KeyError("没有 v%d 的 DDL" % version)
    return MIGRATIONS[version]


def migrate(conn: sqlite3.Connection) -> List[int]:
    """按序执行未应用的迁移，返回本次应用的版本号。

    ``user_version`` 是 SQLite 内置的迁移游标，比自建 meta 表更可靠：
    它跟着文件走，备份/拷贝不会丢。
    """
    cur = conn.cursor()
    current = int(cur.execute("PRAGMA user_version").fetchone()[0])
    applied: List[int] = []
    for version in sorted(MIGRATIONS):
        if version <= current:
            continue
        cur.executescript(MIGRATIONS[version])
        cur.execute("PRAGMA user_version=%d" % version)
        applied.append(version)
    conn.commit()
    return applied
