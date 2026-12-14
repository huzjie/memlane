# 规则表参考

> 本文件由 `tools/gen_rules_doc.py` 从 `memlane/compiler/rules.py` 生成。
> 不要手改 —— 改了会被 CI 的 `--check` 打回来。

规则表是**确定性**的：同样的输入永远给出同样的输出，没有模型调用。
这是刻意的取舍：抽错了要能指出是哪条规则干的，模型给不了这个。

共 **25** 条规则。

## 读取这张表

- **name** — 规则标识，会写进 claim 的 `note` 字段（`rule=<name>`），
  出问题时先在日志里搜它。
- **写入 key** — claim 落在哪个键上。同一 `(scope, key)` 只有一条 `current`，
  所以两条规则写同一个 key 就意味着它们互相取代。
- **priority** — 数值越小越优先。用来决定同一句里多条规则命中时谁先落地。
- **confidence** — 基础置信度。否定句会乘 0.75 降权，但不丢弃。
- **negatable** — 是否允许被判为否定。`False` 的规则（如 `pref.dont`）
  本身就是表达否定，再改写 key 就没有意义了。

## 否定句的 key 改写

命中被判为否定、且规则 `negatable=True` 时，key 会在**最后一段前**插入
`avoid`：`stack.database` → `stack.avoid.database`，
`deploy.forbidden_day` → `deploy.avoid.forbidden_day`。

不是整个换成 `constraint.avoid.<末段>` —— 那样会把领域前缀整条丢掉，
读侧按 `deploy.*` 检索时这条禁止令就再也找不到了。这个 bug 真实存在过，
症状是"禁止令记了，但查不到"。

## 规则一览

| # | name | key | category | priority | confidence | negatable |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `pref.always` | `constraint.always` | constraint | 4 | 0.80 | 是 |
| 2 | `pref.dont` | `constraint.avoid` | constraint | 4 | 0.80 | 否 |
| 3 | `deploy.never` | `deploy.forbidden_day` | deploy | 3 | 0.78 | 是 |
| 4 | `deploy.window` | `deploy.window` | deploy | 3 | 0.80 | 是 |
| 5 | `fact.email` | `contact.email` | fact | 2 | 0.90 | 是 |
| 6 | `fact.port` | `config.port` | fact | 7 | 0.80 | 是 |
| 7 | `fact.migrated` | `stack.migration` | fact | 8 | 0.74 | 是 |
| 8 | `fact.named` | `entity.name` | fact | 9 | 0.72 | 是 |
| 9 | `fact.we_use` | `stack.choice` | fact | 12 | 0.68 | 是 |
| 10 | `pref.language` | `pref.language.code` | preference | 2 | 0.88 | 是 |
| 11 | `pref.style` | `pref.style.rule` | preference | 2 | 0.72 | 是 |
| 12 | `pref.channel` | `pref.channel` | preference | 4 | 0.80 | 是 |
| 13 | `pref.prefer` | `pref.choice` | preference | 5 | 0.82 | 是 |
| 14 | `pref.timezone` | `pref.timezone` | preference | 5 | 0.82 | 是 |
| 15 | `stack.db` | `stack.database` | stack | 3 | 0.86 | 是 |
| 16 | `stack.framework` | `stack.framework` | stack | 4 | 0.84 | 是 |
| 17 | `stack.lang` | `stack.language` | stack | 4 | 0.84 | 是 |
| 18 | `fact.runtime_version` | `stack.runtime.version` | stack | 5 | 0.82 | 是 |
| 19 | `team.owner` | `team.owner` | team | 8 | 0.70 | 是 |
| 20 | `team.reviewer` | `team.reviewer` | team | 8 | 0.70 | 是 |
| 21 | `tool.editor` | `tool.editor` | tool | 5 | 0.80 | 是 |
| 22 | `tool.shell` | `tool.shell` | tool | 6 | 0.78 | 是 |
| 23 | `style.test` | `workflow.test` | workflow | 6 | 0.75 | 是 |
| 24 | `style.branch` | `workflow.branch` | workflow | 7 | 0.72 | 是 |
| 25 | `style.commit` | `workflow.commit.format` | workflow | 7 | 0.72 | 是 |

## 同句多命中的处理

一句话里同一个 key 命中多次，按**两次命中之间有没有分句标点**决定：

- **跨分句**（中间有 `，；。？！`）→ 两条都留。
  「Web 层基于 FastAPI，别再上 Django」是两件独立的事：用什么、别用什么。
- **同分句内**（中间只有 `或/、/和`）→ 收敛成最后一条。
  「部署只能安排在周二或周四」应当记成周四。

一刀切"取最后一条"会让第一种场景丢掉用户明确说的技术选型；
一刀切"都留"会让第二种场景产出一条永远被立刻取代的垃圾 claim。

## 分类统计

| category | 规则数 |
| --- | --- |
| constraint | 2 |
| deploy | 2 |
| fact | 5 |
| preference | 5 |
| stack | 4 |
| team | 2 |
| tool | 2 |
| workflow | 3 |

## 全部匹配正则

把这张表连同 `corpora/` 一起看，能回答「为什么这句没抽出来」。

### `pref.always` → `constraint.always`

- trigger: `(一定\|务必\|必须\|永远\|每次都要)`
- value: `(?:一定\|务必\|必须\|永远\|每次都要)\s*([^\s，。]{2,20})`
- max_value: 20

### `pref.dont` → `constraint.avoid`

- trigger: `(不要\|别\|禁止\|避免\|不能\|不允许)\s*[^\s，。]{2,}`
- value: `(?:不要\|别\|禁止\|避免\|不能\|不允许)\s*([^\s，。]{2,20})`
- max_value: 20

### `deploy.never` → `deploy.forbidden_day`

- trigger: `(?:不要\|别\|禁止\|不能\|不许\|不准\|不得\|严禁\|避免).{0,10}?(?:周[一二三四五六日天]\|星期[一二三四五六日天]\|周末\|节假日)\|(?:周[一二三四五六日天]\|星期[一二三四五六日天]\|周末\|节假日).{0,10}?(?:不要\|别\|禁止\|不能\|不许\|不准\|不得\|严禁)`
- value: `(?:不要\|别\|禁止\|不能\|不许\|不准\|不得\|严禁\|避免).{0,10}?(周[一二三四五六日天]\|星期[一二三四五六日天]\|周末\|节假日)\|(周[一二三四五六日天]\|星期[一二三四五六日天]\|周末\|节假日).{0,10}?(?:不要\|别\|禁止\|不能\|不许\|不准\|不得\|严禁)`
- max_value: 10

### `deploy.window` → `deploy.window`

- trigger: `(部署\|发布\|上线\|发版\|release\|deploy)\|(?:只在\|安排在\|放在\|定在\|改到\|改成\|调整到\|提前到\|推迟到\|挪到\|改为)\s*(?:周[一二三四五六日天]\|星期[一二三四五六日天])`
- value: `(?:只在\|只允许\|只能\|安排在\|放在\|定在\|改到\|改成\|调整到\|提前到\|推迟到\|挪到\|改为)\s*((?:周[一二三四五六日天]\|星期[一二三四五六日天])(?:\s*(?:或\|、\|/\|和)\s*(?:周[一二三四五六日天]\|星期[一二三四五六日天]))*\|工作日\|周末\|每?周[一二三四五六日天]\|每[月周][^\s，。]{0,6})`
- max_value: 20

### `fact.email` → `contact.email`

- trigger: `[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}`
- value: `([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})`
- max_value: 64

### `fact.port` → `config.port`

- trigger: `(端口\|port).{0,6}\d{2,5}`
- value: `(?:端口\|port).{0,6}?(\d{2,5})`
- max_value: 6

### `fact.migrated` → `stack.migration`

- trigger: `(迁到\|迁移到\|搬到\|切到)`
- value: `(?:迁到\|迁移到\|搬到\|切到)\s*([^\s，。]{2,20})`
- max_value: 20

### `fact.named` → `entity.name`

- trigger: `(项目\|服务\|仓库\|repo)(叫\|名称是\|名字是)`
- value: `(?:项目\|服务\|仓库\|repo)(?:叫\|名称是\|名字是)\s*([A-Za-z0-9_\-.]{2,40})`
- max_value: 40

### `fact.we_use` → `stack.choice`

- trigger: `(我们\|咱们\|团队)?(决定\|已经\|现在)(用\|采用\|改用\|换成)`
- value: `(?:决定\|已经\|现在)(?:用\|采用\|改用\|换成)\s*([^\s，。]{2,20})`
- max_value: 20

### `pref.language` → `pref.language.code`

- trigger: `(中文\|英文\|日语\|简体中文\|繁体中文\|汉语\|English\|Chinese)(回复\|回答\|交流\|说话\|沟通\|就行\|即可)\|(用\|说\|讲)(中文\|英文\|日语\|汉语\|English\|Chinese)`
- value: `(中文\|简体中文\|繁体中文\|汉语\|英文\|英语\|日语\|English\|Chinese)(?:回复\|回答\|交流\|说话\|沟通)?`
- max_value: 8

### `pref.style` → `pref.style.rule`

- trigger: `(?:用\|要\|应该\|必须\|喜欢\|偏好\|倾向\|希望\|想要)\s*(?:更)?(?:简洁\|简短\|详细\|口语\|正式\|结构化)\|(?:简洁\|简短\|详细\|口语\|正式\|结构化)\s*(?:的)?\s*(?:方式\|风格\|语气\|回答)`
- value: `(?:用\|要\|应该\|必须\|喜欢\|偏好\|倾向\|希望\|想要)\s*(?:更)?(简洁\|简短\|详细\|口语\|正式\|结构化)\|(简洁\|简短\|详细\|口语\|正式\|结构化)\s*(?:的)?\s*(?:方式\|风格\|语气\|回答)`
- max_value: 12

### `pref.channel` → `pref.channel`

- trigger: `(发我\|发到\|通知我\|找我\|走\|用)(企业微信\|企微\|微信\|飞书\|钉钉\|邮件\|短信\|电话\|Slack\|Teams)`
- value: `(企业微信\|企微\|微信\|飞书\|钉钉\|邮件\|短信\|电话\|Slack\|Teams)`
- max_value: 12

### `pref.prefer` → `pref.choice`

- trigger: `(我\|我们)?(更\|比较\|偏)?(喜欢\|偏好\|倾向于\|prefer)`
- value: `(?:喜欢\|偏好\|倾向于\|prefer)\s*(.{1,40})`
- max_value: 40

### `pref.timezone` → `pref.timezone`

- trigger: `(时区\|时间\|显示).{0,10}(UTC\+0?8\|北京时间\|东八区\|美东时间\|美西时间\|UTC\|GMT)`
- value: `(UTC\+0?8\|北京时间\|东八区\|美东时间\|美西时间\|UTC\|GMT)`
- max_value: 12

### `stack.db` → `stack.database`

- trigger: `(用\|使用\|换成\|换回\|换成\|改回\|改到\|改成\|迁到\|迁移到\|还是用\|决定用\|统一用)\s*(MySQL\|PostgreSQL\|Postgres\|PG\|SQLite\|Oracle\|MongoDB\|Redis\|ClickHouse\|DuckDB\|TiDB)`
- value: `(MySQL\|PostgreSQL\|Postgres\|PG\|SQLite\|Oracle\|MongoDB\|Redis\|ClickHouse\|DuckDB\|TiDB)`
- max_value: 16

### `stack.framework` → `stack.framework`

- trigger: `(用\|使用\|基于)\s*(FastAPI\|Django\|Flask\|Express\|NestJS\|Next\.js\|Nuxt\|Spring\|Gin\|Axum\|Laravel\|Rails\|Svelte)`
- value: `(FastAPI\|Django\|Flask\|Express\|NestJS\|Next\.js\|Nuxt\|Spring\|Gin\|Axum\|Laravel\|Rails\|Svelte)`
- max_value: 16

### `stack.lang` → `stack.language`

- trigger: `(用\|使用\|主语言\|技术栈是?)\s*(Python\|Go\|Rust\|TypeScript\|JavaScript\|Java\|C\+\+\|Kotlin\|Swift)`
- value: `(Python\|Go\|Rust\|TypeScript\|JavaScript\|Java\|C\+\+\|Kotlin\|Swift)`
- max_value: 16

### `fact.runtime_version` → `stack.runtime.version`

- trigger: `(Python\|Node\|Node\.js\|JDK\|Java\|Go\|Golang\|Rust\|Ruby\|PHP\|\.NET).{0,10}?v?\d+(?:\.\d+)?`
- value: `(Python\|Node\.js\|Node\|JDK\|Java\|Go\|Golang\|Rust\|Ruby\|PHP\|\.NET)\s*(?:那边)?\s*(?:的)?\s*(?:版本)?\s*(?:是\|用的是\|用)?\s*(v?\d+(?:\.\d+){0,2})`
- value_join: `' '`
- max_value: 20

### `team.owner` → `team.owner`

- trigger: `(负责\|owner\|负责人)(是\|由)`
- value: `(?:负责\|owner\|负责人)(?:是\|由)\s*([^\s，。]{1,20})`
- max_value: 20

### `team.reviewer` → `team.reviewer`

- trigger: `(review\|评审\|审批).{0,6}(找\|给\|由\|是)`
- value: `(?:review\|评审\|审批).{0,6}(?:找\|给\|由\|是)\s*([^\s，。]{1,20})`
- max_value: 20

### `tool.editor` → `tool.editor`

- trigger: `(我用\|团队用\|统一用)\s*(VS Code\|VSCode\|PyCharm\|IntelliJ\|Vim\|Neovim\|Cursor\|Sublime\|Zed)`
- value: `(VS Code\|VSCode\|PyCharm\|IntelliJ\|Vim\|Neovim\|Cursor\|Sublime\|Zed)`
- max_value: 16

### `tool.shell` → `tool.shell`

- trigger: `(shell\|终端\|命令行)\s*(用\|是\|换成\|改回)`
- value: `(?:shell\|终端\|命令行)\s*(?:用\|是\|换成\|改回)\s*(bash\|zsh\|fish\|PowerShell\|cmd\|nushell)`
- max_value: 16

### `style.test` → `workflow.test`

- trigger: `(测试\|test)(必须\|都要\|一律\|统一)`
- value: `(?:测试\|test)(?:必须\|都要\|一律\|统一)(?:要\|得\|都)?\s*([^\s，。]+(?:\s[^\s，。]+){0,4})`
- max_value: 32

### `style.branch` → `workflow.branch`

- trigger: `(分支\|branch)(命名\|规则\|格式)`
- value: `(?:分支\|branch)(?:命名\|规则\|格式)(?:用\|是\|要\|按)?\s*([^\s，。]+(?:\s[^\s，。]+){0,4}?)(?=\s*(?:这\|那\|的\|吧\|啊\|呢\|$\|[，,。；;]))`
- max_value: 32

### `style.commit` → `workflow.commit.format`

- trigger: `(commit\|提交)(信息\|message\|格式)`
- value: `(?:commit\|提交)(?:信息\|message\|格式)(?:要\|用\|统一用\|遵循\|按)?\s*([^\s，。]+(?:\s[^\s，。]+){0,4})`
- max_value: 32

