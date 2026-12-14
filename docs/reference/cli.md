# CLI 参考

所有命令都可以用 `python -m memlane <command>` 调用，安装后也可用
`memlane <command>`。

```
usage: memlane [-h] [--config CONFIG] [--scope SCOPE] [--json] [--version]
               {init,remember,recall,claims,history,trace,forget,gc,session,ledger,stats,doctor,eval,mcp} ...
```

## 全局参数

| 参数 | 默认 | 含义 |
| --- | --- | --- |
| `--config PATH` | `./memlane.json` | 配置文件。不存在时用内置默认。 |
| `--scope S` | 无 | 作用域，形如 `tenant/subject[/stream]`。 |
| `--json` | 关 | 输出 JSON 而非表格。 |

子命令都可以重复传 `--config` / `--scope` / `--json`（与顶层等价），
写在子命令后面更清晰。

`--scope` 的三段分隔符是 `/`，但存储时的 scope key 用 `\x1f` 拼接。
这是刻意分开的：命令行要好打，存储要防注入。如果 tenant 或 subject
本身含 `/`，用 `--config` 里的显式三段配置，不要指望 CLI 猜。

---

## `init`

初始化记忆目录，创建数据库、账本、默认配置。

```
memlane init --dir data/memlane
```

幂等：已经初始化过的目录不会覆盖。要在已有数据上重建，先自己备份。

---

## `remember`

写入一条记忆。规则表会自动提炼 claim。

```
memlane remember "以后都用中文跟我说话" --scope acme/alice/chat
memlane remember --file notes.txt --kind note --scope acme/alice/docs
cat 会议记录.md | memlane remember --file - --role system
```

| 参数 | 含义 |
| --- | --- |
| `--file PATH` | 从文件读文本，`-` 表示 stdin。 |
| `--role ROLE` | 说话者角色：`user` / `assistant` / `system`。 |
| `--kind KIND` | 记录类型，默认 `message`。 |
| `--no-extract` | 只存 atom，不跑规则提炼。 |
| `--idem KEY` | 幂等键。同键重放是无操作。 |

**返回成功不等于抽出了 claim。** 一句普通的"今天天气不错"会存下 atom
但产出零条 claim，这是正常情况。要确认提炼了什么，用 `--json`：

```bash
memlane remember "部署只能安排在周四" --scope acme/alice/chat --json
# {"atom_id": 12, "claims": [{"key": "deploy.window", "value": "thursday", ...}]}
```

---

## `recall`

按预算召回。

```
memlane recall "部署时间" --scope acme/alice/chat --budget 800
memlane recall --scope acme/alice/chat --strategy recency --limit 10
memlane recall "技术栈" --scope acme/alice/chat --explain
```

| 参数 | 默认 | 含义 |
| --- | --- | --- |
| 位置参数（query） | 空 | BM25 查询。空 = 按衰减排序的当前 claim。 |
| `--budget` | 配置值 | token 预算，硬上限。 |
| `--limit` | 配置值 | 候选数上限。 |
| `--strategy` | 配置值 | `balanced` / `recency` / `claim_first` / `hybrid` / `exact`。 |
| `--style` | `markdown` | `markdown` / `plain` / `json`。 |
| `--explain` | 关 | 打印每条的打分构成。 |

`--explain` 是排查"为什么这条排前面"的唯一手段。它会打出相关度、
衰减、claim 权重三部分各贡献了多少分，而不是一个混合后的总分。

### 三档降级

预算装不下整条 atom 时，引擎降级而不是丢弃：

1. `full` — 完整原文
2. `hit` — 只给命中的那一句
3. `trunc` — 该句的前缀

所以一条异常长的 atom 不会吃掉整个预算。如果一次召回里 `trunc` 占多数，
说明预算太小或 atom 写太长 —— 调预算是治标，把 atom 写短是治本。

---

## `claims`

列出当前生效的事实，不给原文。

```
memlane claims --scope acme/alice/chat
memlane claims --scope acme/alice/chat --prefix stack.
memlane claims --scope acme/alice/chat --atoms
```

| 参数 | 含义 |
| --- | --- |
| `--prefix PREFIX` | 按 key 前缀过滤。`stack.` 只看技术栈。 |
| `--limit N` | 条数上限。 |
| `--atoms` | 附带支撑该 claim 的 atom id。 |

这是最常用的调试命令 —— 不关心措辞，只想知道"它现在认为我是谁"。

---

## `history`

一个 key 的全部世代，包括被取代的。

```
memlane history stack.database --scope acme/alice/chat
```

输出按 generation 升序。被取代的标 `superseded`，当前的标 `current`。
「用户说改回 PostgreSQL」这类对话，用这条命令能看清完整变迁。

---

## `trace`

一条 atom 的来龙去脉：产出了哪些 claim、被谁取代、有没有被 forget。

```
memlane trace 12 --scope acme/alice/chat
```

排查"这条记忆哪来的"用它。atom 被 forget 后正文清空，但 trace 仍然
能看到 digest 和 forget 理由。

---

## `forget`

显式遗忘。**必须给理由。**

```
memlane forget --atom 12 --reason "用户要求删除"
```

正文清空、`digest` 保留、`forget_log` 记下理由。atom 仍然占据它的 claim
key，所以日后重新断言同一个 key 是普通的 supersede，不是"复活"。

不给 `--reason` 会被 argparse 直接拒绝。这不是可以绕过的校验 ——
没有理由的删除事后无法审计，等于没审计。

---

## `gc`

容量回收。**默认只预演。**

```
memlane gc --scope acme/alice/chat
memlane gc --scope acme/alice/chat --apply
memlane gc --scope acme/alice/chat --min-age-days 30
```

| 参数 | 默认 | 含义 |
| --- | --- | --- |
| `--apply` | 关 | 真的删。不加只打印计划。 |
| `--min-age-days` | 7 | 保护比这更新的数据。 |

报告里会把"候选"和"因何跳过"分开列：`protected_by_claim`、
`protected_by_age`、`protected_by_recent`。**先看 `protected_by_claim`
这个数** —— 它大说明 GC 想删掉还在支撑当前 claim 的数据，
通常是保留窗口设得太激进，而不是数据真的该清。

---

## `session`

会话对齐。检查当前会话是否偏离了既定目标。

```
memlane session --scope acme/alice/chat
memlane session --scope acme/alice/chat --json
```

输出「目标 / 已完成 / 下一步」三段复述，以及漂移检测结果。
长会话里模型跑偏是常态，这个命令的产出可以直接塞回 system message
把注意力拉回来。

---

## `ledger`

账本操作：校验链、看头摘要。

```
memlane ledger
memlane ledger --verify
memlane ledger --head
```

链校验从头到尾走一遍 `prev` 指针，报告第一处分歧。中间被删掉的条目由
`find_gaps()` 抓 —— 单纯向前遍历会让"从中间抽走一条"通过检查。

`digest` 涵盖时间戳，所以同一内容在不同时间写入的 digest 不同。
这是刻意的：它让重放可被发现。

---

## `stats`

```
memlane stats --scope acme/alice/chat
```

打印各状态的 atom 数、当前与已取代的 claim 数、每作用域行数、账本大小、
头摘要。**报 bug 时贴这个。**

注意 JSON 里的形状：`stats["claims"]["current"]` 是数字，
`stats["claims"]` 是 dict 不是 int。

---

## `doctor`

41 项不变量断言。

```
memlane doctor
memlane doctor --quiet      # 只打印失败项
```

分组：`integrity` / `recall` / `ledger` / `isolation` / `gc` / `perf`。
有失败时退出码非零。

检查项通过 `DOCTOR_REGISTRY` 注册。如果没有任何注册（比如打包时漏了
`evals` 包），`doctor()` 会抛错而不是返回空列表 —— **静默全绿的检查器
比没有检查器更危险。**

行为不对时先跑这个。它比推理"我破坏了哪条不变量"快得多。

---

## `eval`

```
memlane eval --cases configs/eval-cases.json
memlane eval --cases configs/eval-cases.json --json
```

每条用例是一串 `remember` / `expect` 步骤。套件是**可重复运行**的：
作用域按每次运行的 nonce 加后缀，所以第二遍不会读到第一遍写的 claim。
这个修复之前，14 条用例里有 8 条在第二次运行时失败。

干净检出的期望结果是 `14/14`。

---

## `mcp`

以 MCP stdio 服务运行，供支持 MCP 的客户端直接接入。

```
memlane mcp --scope acme/alice/chat
```

暴露的工具：`remember`、`recall`、`claims`、`forget`、`stats`。
stdio 模式下 stdout 只用于协议通信，日志走 stderr。

---

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 检查未通过（doctor / eval / ledger），或命令被拒绝 |
| 2 | 参数错误、文件不存在、数据库不可读 |

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `MEMLANE_CONFIG` | `--config` 的默认值 |
| `MEMLANE_SCOPE` | `--scope` 的默认值 |
| `MEMLANE_DB` | 覆盖配置里的数据库路径 |
| `MEMLANE_JOURNAL` | 覆盖配置里的账本路径 |

命令行参数永远优先于环境变量。
