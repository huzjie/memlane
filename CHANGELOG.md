# Changelog / 变更日志

本文件格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### 计划中

- 可插拔检索策略（语义索引挂在同一个 `LexicalIndex` 协议后面）
- 按租户的配额记账（叠在 `budget` 之上）
- MCP resource 读取的桥接适配器

## [1.0.0] - 2026-12-14

首个公开版本。完整的记忆层：不可变原始 atom、可仲裁的 claim、链式哈希账本、
三档预算召回、确定性规则提炼、以及自检的 `doctor`。

### 新增

- **contract** — `canonical_json` / `stable_hash`（排序键、固定分隔符、
  UTF-8、无浮点漂移）；`Scope` 三段冻结键（`tenant`、`subject`、`stream`）
  用 `\x1f` 拼接；`Decay` 四条曲线（`exponential` / `power` / `step` /
  `none`）；`ClaimKey`、`Atom`、`RecallResult`（字段 `tokens_used`）、
  带 `prev` 指针的 `Receipt`。
- **store** — SQLite schema v6，含 atoms、claims、claim 世代、receipts、
  BM25 倒排索引和 `forget_log`。`AtomStore` 保留被取代的 atom；
  `ClaimStore` 为每个 `(scope, key)` 维护恰好一条 `current`，
  以及单调递增的世代计数。
- **ledger** — append-only JSONL 账本。`ChainVerifier` 走 `prev` 链报告
  断点；`Replay` 重建状态；`rotate` 与 `compact` 归档而不丢 digest。
- **compiler** — 25 条确定性规则，抽取偏好、事实、约束和部署窗口。
  **不调用任何模型。** 否定判定独立成 `negation.py`，含时间标记豁免、
  半截短语过滤、理由从句抑制、以及用于检索的反向别名展开。
- **runtime** — `Engine.remember` / `recall` / `doctor` / `stats` /
  `session` / `verify_ledger`。召回按 token 预算三档组装：全文、命中句、
  截断前缀。会话支持基于 checkpoint 的漂移检测。
- **evals** — 41 项 `doctor` 检查，分 integrity / recall / ledger /
  isolation / gc / perf 六组，通过 `DOCTOR_REGISTRY` 可插拔，
  使 runtime 从不 import evals。14 条文件驱动的评测用例。
- **bridges** — 把记忆投影成纯文本提示词的适配器，带各自预算。
- **cli** — `init` / `remember` / `recall` / `claims` / `history` /
  `trace` / `forget` / `gc` / `session` / `ledger` / `stats` / `doctor` /
  `eval` / `mcp`。
- **configs** — 12 套预设覆盖编码助手、客服、批处理、边缘离线、严格审计、
  多租户 SaaS 等；6 份 JSON Schema；14 条评测用例。
- **语料库** — `corpora/` 六份 JSONL，35 条真实句子，其中 6 条负例专门
  守边界。由 `_build.py` 生成，`tests/test_corpora.py` 全量回归。
- **运维** — Docker、docker-compose、Kubernetes StatefulSet
  （replicas 1、ReadWriteOnce）带 verify/gc CronJob、systemd unit 与 timer、
  nginx 反代配置、Helm chart。
- **CI** — `ci.yml`（3 系统矩阵、lint、依赖扫描、分层扫描、预设扫描、
  Docker 冒烟、Helm 断言）、`release.yml`（wheel + GitHub release +
  ghcr 镜像）、`nightly.yml`（并发压力、幂等竞态、SIGKILL 崩溃恢复、
  规则与 scope fuzz）。
- **文档** — 16 篇 ADR、4 篇指南、3 篇参考。

### 修复

以下都在首发之前落地，但值得记录 —— 每一条都是**静默失败**：
不抛异常，只是行为错了。

- **配置了衰减但被忽略。** `RuntimeConfig` 没有 `decay` 字段，所以
  `read.py` 只能看到 `atom.meta.decay` 或硬编码的 30 天指数。
  改配置文件里的 `decay` 什么都不变，也不报错。补了字段、
  接了 `to_dict`/`from_dict`，并把解析改成三级优先。
- **预设根本加载不了。** 预设文件是嵌套结构（`weights`/`recall`/`gc`），
  `RuntimeConfig` 是扁平的，而 `from_dict` 拒绝未知键。
  加了 `from_preset` / `load_preset` 做显式映射。
- **`Decay("none", 0, ...)` 构造即报错。** `kind="none"` 时半衰期用不上，
  但 `__post_init__` 仍要求正数。两套预设写了 `0`，只在加载时才炸。
  改成一年，并给 `check_presets.py` 加了断言。
- **评测套件不可重入。** 用例复用固定作用域，第二遍读到第一遍写的 claim，
  14 条只过 6 条。给作用域加了 nonce，并把 scope key 折进幂等基。
  现在每次都是 14/14。
- **否定 key 改写丢掉领域前缀。** `deploy.forbidden_day` 被改写成
  `constraint.avoid.day`，按 `deploy.*` 检索时禁止令彻底不可见。
  改成「在最后一段前插入 `avoid`」：`deploy.avoid.forbidden_day`。
  详见 ADR-016。
- **同句同 key 多命中一刀切。** 对「周二或周四」取最后是对的，
  对「用 FastAPI，别上 Django」丢掉前半句则是错的。改成按两次命中之间
  有无分句标点区分：跨分句两条都留，同分句收敛到最后一条。
- **改口的理由被当成新决定。** 「还是改回 PostgreSQL 吧，MySQL 的
  JSON 支持太弱了」按"取最后"收敛成 `mysql` —— **选型恰好反了**。
  加了理由从句抑制（`因为` / `太弱` / `不支持` 等标记）。
  这是最坏的一类错误：用户说得清清楚楚，系统记下相反的结论。
- **`Rule.match` 只返回第一条命中。** 一个规则在一句里只有第一次命中
  被看见，「周二或周四」的第二个值、「别用中文，用英文」的后一个值
  全部丢失。改成 `match_all` + `finditer`。
- **`Go 1.22 起就不用循环变量了` 被判成否定。** 时间标记正则错了两次
  （先漏了「起就」，后错判 `m.start()` 的位置）。位置敏感的正则必须
  打印出来调试，不能靠推理。记在 ADR-014。
- **`Python 3.11` 被抽成 `python`。** value pattern 有两个捕获组，
  只读了第 1 组。加了 `Rule.value_join`。
- **`pref.style` 在可选组未匹配时崩溃。** `group(1)` 返回 `None`。
  退到第一个非 `None` 组，再退到 `group(0)`。
- **`pref.dont` 产出半截值**，如 `constraint.avoid = "整英文了"`、
  `"升到"`。加了 `_looks_like_phrase()`，按动词前缀和语气词尾判定。
- **`UTC+8` 被截成 `UTC`。** 交替顺序问题 —— 先匹配先赢。
  `UTC\+0?8` 现在排在裸 `UTC` 前面。
- **`Conventional Commits` 被截成 `Conventional`。** value pattern 遇到
  空格就停。改成允许单空格词组。
- **`周末和节假日一律不许上线` 完全漏抽。** 禁止令正则只认否定词在前，
  而书面通知里否定词在后的写法更常见。补了第二种语序。

### 移除

- 无。这是首个版本。

[Unreleased]: https://github.com/huzjie/memlane/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/huzjie/memlane/releases/tag/v1.0.0
