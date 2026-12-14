"""规则库。

每条规则是「触发形态 → claim key 模板 + 值提取方式」。

设计上刻意**不用大模型**。理由不是省成本，是三条工程性质：

1. **确定性**：同一段对话跑两次，抽出的 claim 必须完全一致。
   否则"为什么昨天记住了今天没记住"无法回答，用户没法信任
2. **可测试**：300 条规则可以逐条写单测；一个提示词只能整体评估
3. **可解释**：``Rule.name`` 会进 claim 的 ``note``，用户可以问
   "这条记忆是怎么抽出来的"

代价是覆盖率有限 —— 中文表达太灵活。所以架构上留了 LLM 提炼器
（``llm_extractor.py``，可选装），两者产出同一种 ``Claim``，
外部可以按 confidence 混用。但**默认路径必须零依赖可跑**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Pattern, Tuple

# 值里不该出现的尾巴：句末标点、连词、语气词
_TRIM = "。，；！？、,.;!? \t\r\n　…~～\"'“”‘’（）()[]{}<>《》"

# 值里出现这些字符说明跨了多件事（正则贪婪吃到了下一个分句）
_BAD_VALUE_CHARS = re.compile(r"[。！？；;，,\n]")

# 纯动词短语不构成事实值：``不要上线`` 里的``上线`` 是动作不是约束对象
_VERB_ONLY = frozenset(
    "上线 部署 发布 发版 合并 提交 推送 提交代码 删库 重启 回滚 更新 "
    "deploy release push merge commit restart rollback".split())

_STOP_VALUE = frozenset(
    "的 了 是 吧 啊 呢 吗 哦 嗯 一下 点 些 这个 那个 这样 那样 它 他 她".split())

# 「不要 X」里的 X 若以这些动词开头，多半是动宾短语而非约束对象。
# 判据来自实际踩坑样本，不是拍脑袋：``别整英文了`` / ``别升到 3.12`` /
# ``别发邮件`` 里只有第三个是可复用的约束对象（渠道）。
_PHRASE_VERB_PREFIX = (
    "整", "弄", "搞", "干", "做", "升", "降", "改", "换", "删", "加", "装",
    "升到", "降级", "弄成", "搞成", "整成", "写", "跑", "走",
    # 副词 + 动词：``别再用 MySQL`` 抽出的 ``再用`` / ``别再上 Django``
    # 抽出的 ``再上`` / ``别一次给我`` 抽出的 ``一次给我``。
    # 这些都是"半句"，不能当约束对象。
    "再", "又", "还", "也", "都", "就", "一次", "一直", "老是", "总",
    # "用" 单字开头也是半句（``别用 X`` 的对象是 X，不是"用"）。
    "用",
)

# 以语气词 / 时态助词收尾的值同样是半句话
_PHRASE_TAIL = ("了", "着", "过", "吧", "啊", "呢", "哦", "哈", "嘛")


def _looks_like_phrase(value: str) -> bool:
    """粗判一个值是不是「半截动宾短语」而不是可复用的约束对象。

    两道判据：以动词/副词开头，或以语气词/助词收尾。命中任一条即视为
    半句。这个过滤器会让「别整英文了」这种句子抽不出 constraint.avoid ——
    这是**故意的**，宁可漏一条，也不要往约束表里塞一条永远检索不到的垃圾。
    """
    v = value.strip()
    if len(v) < 2:
        return True
    # 整条值只有动词/副词的时间状语部分，没有任何名词性成分
    for p in _PHRASE_VERB_PREFIX:
        if v == p or v.startswith(p):
            return True
    for t in _PHRASE_TAIL:
        if v.endswith(t):
            return True
    return False


def trim_value(raw: str, max_len: int = 60) -> str:
    v = raw.strip().strip(_TRIM)
    # 句末语气词：``周五吧`` → ``周五``
    for tail in ("一下", "吧", "啊", "呢", "哦", "嗯", "哈", "嘛"):
        if v.endswith(tail) and len(v) > len(tail) + 1:
            v = v[:-len(tail)]
    v = v.strip().strip(_TRIM)
    if len(v) > max_len:
        v = v[:max_len].rstrip()
    return v


@dataclass
class Rule:
    """一条抽取规则。"""

    name: str
    key_template: str
    category: str
    # 命中后用于抠值的正则；第 1 组是值
    value_pattern: str = r"(.{1,40})"
    # 触发规则：句子必须匹配它（无则只看 key_template 的锚词）
    trigger: str = ""
    confidence: float = 0.75
    # 通用规则 vs 领域规则。领域规则只在对应 scope 启用
    domain: str = "general"
    negatable: bool = True
    priority: int = 10
    notes: str = ""
    # 值允许的最大长度。超过说明正则吃进了一整句，宁可丢也不留半句
    max_value: int = 30
    # 多捕获组时如何拼接。为空则只取第 1 组。
    # 只在"复合值"规则上使用（如 runtime + version）。
    value_join: str = ""
    _trigger_re: Optional[Pattern[str]] = field(default=None, repr=False)
    _value_re: Optional[Pattern[str]] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.trigger:
            self._trigger_re = re.compile(self.trigger)
        self._value_re = re.compile(self.value_pattern)

    def match(self, sentence: str) -> Optional["RuleHit"]:
        hits = self.match_all(sentence)
        return hits[0] if hits else None

    def match_all(self, sentence: str) -> List["RuleHit"]:
        """一条规则在一句里可能命中多次。

        ``部署只能安排在周二或周四`` 会先后命中 ``周二`` 和 ``周四``；
        ``以后都别用中文，用英文`` 会先后命中 ``中文`` 和 ``英文``。
        早期只用 ``search`` 取第一个，语义上就等于「用户说的后半句被丢掉」——
        最典型的后果是改口场景：用户先说要周二又要周四，记忆停在周二。

        调用方（``Extractor._extract_sentence``）会对同一 key 的多次命中
        取最后一次，这里负责把全部命中如实交出去。
        """
        if self._trigger_re is not None:
            if not self._trigger_re.search(sentence):
                return []
        if self._value_re is None:
            return []
        out: List["RuleHit"] = []
        for m in self._value_re.finditer(sentence):
            hit = self._hit_from_match(m)
            if hit is not None:
                out.append(hit)
        return out

    def _hit_from_match(self, m: "Match[str]") -> Optional["RuleHit"]:
        # 取值。这里有两种容易出事的写法，都在下面做了防御：
        #
        # ① ``value_join`` 为空但正则有多组 —— 只取第 1 组，
        #    而第 1 组可能是**可选组**且没参与匹配 → ``group(1)`` 返回 None，
        #    接着 ``trim_value(None)`` 直接 AttributeError。
        #    （真实触发句：「回答要简洁，别一上来就长篇大论」，
        #      pref.style 的 value_pattern 前两组都是可选的）
        # ② 全部组都没匹配上 —— 退化成取 ``group(0)`` 整个匹配串。
        if self.value_join and len(m.groups()) > 1:
            raw = self.value_join.join(g for g in m.groups() if g)
        else:
            raw = m.group(1) if m.groups() else m.group(0)
            if raw is None:
                parts = [g for g in m.groups() if g]
                raw = parts[0] if parts else m.group(0)
        if raw is None:
            return None
        value = trim_value(raw, self.max_value)
        if not value or value in _STOP_VALUE:
            return None
        # 值里含句读说明跨了多件事，抽出来的是半句话
        if _BAD_VALUE_CHARS.search(value):
            return None
        # 纯动词不构成事实（``不要上线`` 的``上线`` 不是约束对象）
        if value in _VERB_ONLY:
            return None
        # ``不要`` 后面跟的常是半截动宾短语：``别整英文了``→``整英文了``、
        # ``别升到 3.12``→``升到``。这类值以动词开头或以语气词收尾，
        # 抽出来只会污染约束表，且永远检索不到——所以直接丢弃。
        if self.key_template == "constraint.avoid" and _looks_like_phrase(value):
            return None
        span = ((m.start(1), m.end(1)) if m.groups() and m.group(1) is not None
                else (m.start(), m.end()))
        return RuleHit(rule=self, value=value, span=span)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "key": self.key_template,
                "category": self.category, "confidence": self.confidence,
                "domain": self.domain, "priority": self.priority}


@dataclass
class RuleHit:
    rule: Rule
    value: str
    span: Tuple[int, int] = (0, 0)
    negated: bool = False

    @property
    def key(self) -> str:
        return self.rule.key_template

    @property
    def confidence(self) -> float:
        base = self.rule.confidence
        # 否定语气降置信度而不是丢弃：``不要用 MySQL`` 本身也是一条事实
        return round(base * (0.75 if self.negated else 1.0), 3)


# ---------------------------------------------------------------------------
# 规则表
# ---------------------------------------------------------------------------
#
# key 全部是点分小写，与 contract.claim 的 normalize_key 兼容。
# 第一段是领域（pref/style/deploy/db/team/tool/workflow/constraint），
# 这样 ``list --prefix pref`` 就能拉出全部偏好。
#
# 值一律取"主语之后的短语"，不尝试做完整句法分析：
# 中文没有形态标记，句法分析的错误率高于收益。

RULES: List[Rule] = [
    # --- 偏好 / 风格 ---
    Rule("pref.prefer", "pref.choice", "preference",
         trigger=r"(我|我们)?(更|比较|偏)?(喜欢|偏好|倾向于|prefer)",
         value_pattern=r"(?:喜欢|偏好|倾向于|prefer)\s*(.{1,40})",
         confidence=0.82, priority=5, max_value=40),
    # 优先级要低于 pref.dont（4），否则「我更喜欢简洁的回答方式，别一次给我
    # 两千字」这句里 pref.style 先落地，pref.dont 的否定语义反而被后续覆盖。
    #
    # trigger 要覆盖「更喜欢简洁的」这种口语说法：原 trigger 只认
    # 用/要/应该/必须，于是「我更喜欢简洁的回答方式」整句漏抽 ——
    # 而这恰恰是最自然的中文表达。
    Rule("pref.style", "pref.style.rule", "preference",
         trigger=(r"(?:用|要|应该|必须|喜欢|偏好|倾向|希望|想要)\s*(?:更)?"
                  r"(?:简洁|简短|详细|口语|正式|结构化)"
                  r"|(?:简洁|简短|详细|口语|正式|结构化)\s*(?:的)?\s*(?:方式|风格|语气|回答)"),
         value_pattern=(r"(?:用|要|应该|必须|喜欢|偏好|倾向|希望|想要)\s*(?:更)?(简洁|简短|详细|口语|正式|结构化)"
                        r"|(简洁|简短|详细|口语|正式|结构化)\s*(?:的)?\s*(?:方式|风格|语气|回答)"),
         confidence=0.72, priority=2, max_value=12),
    # 值必须是"具体对象"，所以要求后面跟名词性成分（含中文/字母数字）
    Rule("pref.dont", "constraint.avoid", "constraint",
         trigger=r"(不要|别|禁止|避免|不能|不允许)\s*[^\s，。]{2,}",
         value_pattern=r"(?:不要|别|禁止|避免|不能|不允许)\s*([^\s，。]{2,20})",
         confidence=0.8, priority=4, negatable=False, max_value=20),
    Rule("pref.always", "constraint.always", "constraint",
         trigger=r"(一定|务必|必须|永远|每次都要)",
         value_pattern=r"(?:一定|务必|必须|永远|每次都要)\s*([^\s，。]{2,20})",
         confidence=0.8, priority=4, max_value=20),
    # 语言偏好有两种常见说法，都要接住：
    #   ① 后置："用中文回复 / 中文回答"
    #   ② 前置："都用中文跟我说话 / 说中文就行"
    # 早期只写了 ①，于是「以后都用中文跟我说话」整句漏掉，
    # 反而被 pref.dont 抢去，抽出一条 constraint.avoid = "整英文了" 的垃圾。
    Rule("pref.language", "pref.language.code", "preference",
         trigger=(r"(中文|英文|日语|简体中文|繁体中文|汉语|English|Chinese)"
                  r"(回复|回答|交流|说话|沟通|就行|即可)|"
                  r"(用|说|讲)(中文|英文|日语|汉语|English|Chinese)"),
         value_pattern=(r"(中文|简体中文|繁体中文|汉语|英文|英语|日语|English|Chinese)"
                        r"(?:回复|回答|交流|说话|沟通)?"),
         confidence=0.88, priority=2, max_value=8),
    # 时区偏好。``北京时间`` / ``UTC+8`` / ``东八区`` 归一后都是 Asia/Shanghai，
    # 归一放在 resolve.canonical_value 里做，规则层只负责把词抠出来。
    #
    # ⚠️ 交替顺序有讲究：``UTC\+08?`` 必须排在裸 ``UTC`` 前面。
    # 正则交替是"先匹配先赢"，早期把 ``UTC`` 写在前，
    # ``UTC+8`` 被切成 ``UTC``，于是 Asia/Shanghai 变成 UTC —— 差 8 小时。
    Rule("pref.timezone", "pref.timezone", "preference",
         trigger=(r"(时区|时间|显示).{0,10}"
                  r"(UTC\+0?8|北京时间|东八区|美东时间|美西时间|UTC|GMT)"),
         value_pattern=r"(UTC\+0?8|北京时间|东八区|美东时间|美西时间|UTC|GMT)",
         confidence=0.82, priority=5, max_value=12),
    # 通知渠道："发我企业微信" / "直接飞书找我" / "走钉钉"。
    # 这是最高频、也最容易被忽略的一类偏好——记不住就每次都要重说一遍。
    Rule("pref.channel", "pref.channel", "preference",
         trigger=(r"(发我|发到|通知我|找我|走|用)"
                  r"(企业微信|企微|微信|飞书|钉钉|邮件|短信|电话|Slack|Teams)"),
         value_pattern=r"(企业微信|企微|微信|飞书|钉钉|邮件|短信|电话|Slack|Teams)",
         confidence=0.8, priority=4, max_value=12),

    # --- 部署 / 发布 ---
    #
    # value_pattern 里带 ``(?:改到|改成|调整到|提前到|推迟到)?`` 这个可选前缀，
    # 是为了一句很常见的话：「改一下，部署改到周二」。
    # 早期只认 ``只在|安排在|放在|定在``，「改到」完全不命中 ——
    # 而这正是用户最常说的改口方式，等于"改了它却记不住"。
    # 部署窗口。两类说法都要接住：
    #   ① 带场景词："上线改到周二"  —— trigger 命中「上线」
    #   ② 光杆改口："改到周二"      —— 没有场景词，但上一轮刚聊过部署
    # 早期只写了 ①，于是多轮对话里「改到周四」这种最自然的改口全丢，
    # 记忆停在第一次说的周三 —— 用户会觉得"它没在听"。
    Rule("deploy.window", "deploy.window", "deploy",
         trigger=(r"(部署|发布|上线|发版|release|deploy)|"
                  r"(?:只在|安排在|放在|定在|改到|改成|调整到|提前到|推迟到|挪到|改为)"
                  r"\s*(?:周[一二三四五六日天]|星期[一二三四五六日天])"),
         value_pattern=(r"(?:只在|只允许|只能|安排在|放在|定在|改到|改成|"
                        r"调整到|提前到|推迟到|挪到|改为)\s*"
                        # 先吃「A 或 B」的复合说法，否则 ``周[一二三四五六日天]``
                        # 在 ``周二或周四`` 上只吃到「周二」就停，
                        # 用户后说的「周四」被静默丢掉（取最后值也取不到它）。
                        r"((?:周[一二三四五六日天]|星期[一二三四五六日天])"
                        r"(?:\s*(?:或|、|/|和)\s*(?:周[一二三四五六日天]|星期[一二三四五六日天]))*"
                        r"|工作日|周末|每?周[一二三四五六日天]|每[月周][^\s，。]{0,6})"),
         confidence=0.8, priority=3, max_value=20),
    # 禁止发的日子。``.{0,6}`` 太紧：「周末和节假日一律不许上线」里
    # 「不许」离「周末」有 5 个字符，加上「一律」就超了，整句漏抽。
    # 放宽到 ``.{0,10}?`` 并补上「不许 / 不准 / 不得 / 严禁」这一族说法。
    #
    # 注意这条和 pref.dont 会同时命中同一句（「别在周五发版」既给
    # deploy.forbidden_day=friday，也给 constraint.avoid=在周五发版）。
    # 这是设计取舍：pref.dont 的产物由 _looks_like_phrase 过滤掉以动词/
    # 副词开头的半句，「在周五发版」以「在」开头 —— **故意不把它加进
    # 动词前缀表**，因为它作为一条独立约束是可以检索的（"哪些事不许干"）。
    Rule("deploy.never", "deploy.forbidden_day", "deploy",
         # 中文的禁止令有两种语序，都要认：
         #   ① 否定词在前：「别在周五发版」「不要周末上线」
         #   ② 否定词在后：「周末和节假日一律不许上线」「周五禁止发版」
         # 早期只写了 ①，于是 ② 整整一类句子全漏 —— 而 ② 恰恰是
         # 书面通知里最常见的写法（"周末一律不许上线"）。
         trigger=(r"(?:不要|别|禁止|不能|不许|不准|不得|严禁|避免)"
                  r".{0,10}?(?:周[一二三四五六日天]|星期[一二三四五六日天]|周末|节假日)"
                  r"|(?:周[一二三四五六日天]|星期[一二三四五六日天]|周末|节假日)"
                  r".{0,10}?(?:不要|别|禁止|不能|不许|不准|不得|严禁)"),
         value_pattern=(r"(?:不要|别|禁止|不能|不许|不准|不得|严禁|避免)"
                        r".{0,10}?(周[一二三四五六日天]|星期[一二三四五六日天]|周末|节假日)"
                        r"|(周[一二三四五六日天]|星期[一二三四五六日天]|周末|节假日)"
                        r".{0,10}?(?:不要|别|禁止|不能|不许|不准|不得|严禁)"),
         confidence=0.78, priority=3, max_value=10),

    # --- 数据库 / 技术栈 ---
    # 数据库选型。"改回 / 换回 / 退回 / 还是用" 这几种口语改口必须认，
    # 否则用户明明说了"改回 PostgreSQL"，记忆还停在 MySQL。
    Rule("stack.db", "stack.database", "stack",
         trigger=(r"(用|使用|换成|换回|换成|改回|改到|改成|迁到|迁移到|还是用|"
                  r"决定用|统一用)\s*"
                  r"(MySQL|PostgreSQL|Postgres|PG|SQLite|Oracle|MongoDB|Redis|"
                  r"ClickHouse|DuckDB|TiDB)"),
         value_pattern=r"(MySQL|PostgreSQL|Postgres|PG|SQLite|Oracle|MongoDB|Redis|ClickHouse|DuckDB|TiDB)",
         confidence=0.86, priority=3, max_value=16),
    Rule("stack.lang", "stack.language", "stack",
         trigger=r"(用|使用|主语言|技术栈是?)\s*(Python|Go|Rust|TypeScript|JavaScript|Java|C\+\+|Kotlin|Swift)",
         value_pattern=r"(Python|Go|Rust|TypeScript|JavaScript|Java|C\+\+|Kotlin|Swift)",
         confidence=0.84, priority=4, max_value=16),
    Rule("stack.framework", "stack.framework", "stack",
         trigger=r"(用|使用|基于)\s*(FastAPI|Django|Flask|Express|NestJS|Next\.js|Nuxt|Spring|Gin|Axum|Laravel|Rails|Svelte)",
         value_pattern=r"(FastAPI|Django|Flask|Express|NestJS|Next\.js|Nuxt|Spring|Gin|Axum|Laravel|Rails|Svelte)",
         confidence=0.84, priority=4, max_value=16),

    # --- 编码规范 ---
    #
    # 这三条的值都是「短语而非单词」：「Conventional Commits」「feature/xxx」
    # 「覆盖边界条件」。原来的 ``[^\s，。]{2,24}`` 遇到空格就停，
    # ``Conventional Commits`` 被截成 ``Conventional`` —— 值看起来对，
    # 实际检索不到，也永远匹配不上用户下次完整的说法。
    # 改成允许单空格的词组：``[^\s，。]+(?:\s[^\s，。]+){0,4}``。
    # 不放开多空格是为了不把整句吞进来。
    Rule("style.test", "workflow.test", "workflow",
         trigger=r"(测试|test)(必须|都要|一律|统一)",
         value_pattern=(r"(?:测试|test)(?:必须|都要|一律|统一)"
                        r"(?:要|得|都)?\s*([^\s，。]+(?:\s[^\s，。]+){0,4})"),
         confidence=0.75, priority=6, max_value=32),
    Rule("style.commit", "workflow.commit.format", "workflow",
         trigger=r"(commit|提交)(信息|message|格式)",
         value_pattern=(r"(?:commit|提交)(?:信息|message|格式)"
                        r"(?:要|用|统一用|遵循|按)?\s*([^\s，。]+(?:\s[^\s，。]+){0,4})"),
         confidence=0.72, priority=7, max_value=32),
    Rule("style.branch", "workflow.branch", "workflow",
         trigger=r"(分支|branch)(命名|规则|格式)",
         value_pattern=(r"(?:分支|branch)(?:命名|规则|格式)"
                        r"(?:用|是|要|按)?\s*([^\s，。]+(?:\s[^\s，。]+){0,4}?)"
                        # 尾部修饰语要截掉：「feature/xxx **这种格式**」
                        # 里的「这种格式」是解释，不是值的一部分。
                        r"(?=\s*(?:这|那|的|吧|啊|呢|$|[，,。；;]))"),
         confidence=0.72, priority=7, max_value=32),

    # --- 团队 / 协作 ---
    Rule("team.reviewer", "team.reviewer", "team",
         trigger=r"(review|评审|审批).{0,6}(找|给|由|是)",
         value_pattern=r"(?:review|评审|审批).{0,6}(?:找|给|由|是)\s*([^\s，。]{1,20})",
         confidence=0.7, priority=8, max_value=20),
    Rule("team.owner", "team.owner", "team",
         trigger=r"(负责|owner|负责人)(是|由)",
         value_pattern=r"(?:负责|owner|负责人)(?:是|由)\s*([^\s，。]{1,20})",
         confidence=0.7, priority=8, max_value=20),

    # --- 工具 ---
    Rule("tool.editor", "tool.editor", "tool",
         trigger=r"(我用|团队用|统一用)\s*(VS Code|VSCode|PyCharm|IntelliJ|Vim|Neovim|Cursor|Sublime|Zed)",
         value_pattern=r"(VS Code|VSCode|PyCharm|IntelliJ|Vim|Neovim|Cursor|Sublime|Zed)",
         confidence=0.8, priority=5, max_value=16),
    # 「shell 用 zsh」是最短的说法：场景词与动词之间可能有空格，
    # 早期写成 ``(shell|终端|命令行)(用|是)`` 无法跨过 ``shell `` 的空白。
    Rule("tool.shell", "tool.shell", "tool",
         trigger=r"(shell|终端|命令行)\s*(用|是|换成|改回)",
         value_pattern=(r"(?:shell|终端|命令行)\s*(?:用|是|换成|改回)\s*"
                        r"(bash|zsh|fish|PowerShell|cmd|nushell)"),
         confidence=0.78, priority=6, max_value=16),

    # --- 事实型（中文最常用的说法）---
    Rule("fact.we_use", "stack.choice", "fact",
         trigger=r"(我们|咱们|团队)?(决定|已经|现在)(用|采用|改用|换成)",
         value_pattern=r"(?:决定|已经|现在)(?:用|采用|改用|换成)\s*([^\s，。]{2,20})",
         confidence=0.68, priority=12, max_value=20),
    Rule("fact.migrated", "stack.migration", "fact",
         trigger=r"(迁到|迁移到|搬到|切到)",
         value_pattern=r"(?:迁到|迁移到|搬到|切到)\s*([^\s，。]{2,20})",
         confidence=0.74, priority=8, max_value=20),
    Rule("fact.named", "entity.name", "fact",
         trigger=r"(项目|服务|仓库|repo)(叫|名称是|名字是)",
         value_pattern=r"(?:项目|服务|仓库|repo)(?:叫|名称是|名字是)\s*([A-Za-z0-9_\-.]{2,40})",
         confidence=0.72, priority=9, max_value=40),
    Rule("fact.port", "config.port", "fact",
         trigger=r"(端口|port).{0,6}\d{2,5}",
         value_pattern=r"(?:端口|port).{0,6}?(\d{2,5})",
         confidence=0.8, priority=7, max_value=6),
    # 运行时版本："锁死 Python 3.11" / "Node 18" / "JDK 17" / "Go 1.22"。
    # 版本号必须整块抠（``3.11`` 而不是 ``3``），而且 trigger 要能认出
    # "锁死/固定/钉在/别升到" 这类约束语气——它们是版本号最常见的上下文。
    #
    # ⚠️ 这里踩过一个坑：早期 value_pattern 只写了两个捕获组，
    # ``Python 3.11`` 抽出来是 ``python``，版本号整个丢了 ——
    # 记忆里只剩"用 Python"，用户问"几版"永远答不上来。
    # 现在改成用 join 把两个组拼起来（见 Rule.value_join）。
    Rule("fact.runtime_version", "stack.runtime.version", "stack",
         trigger=(r"(Python|Node|Node\.js|JDK|Java|Go|Golang|Rust|Ruby|PHP|\.NET)"
                  r".{0,10}?v?\d+(?:\.\d+)?"),
         value_pattern=r"(Python|Node\.js|Node|JDK|Java|Go|Golang|Rust|Ruby|PHP|\.NET)\s*(?:那边)?\s*(?:的)?\s*(?:版本)?\s*(?:是|用的是|用)?\s*(v?\d+(?:\.\d+){0,2})",
         value_join=" ", confidence=0.82, priority=5, max_value=20),
    Rule("fact.email", "contact.email", "fact",
         trigger=r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
         value_pattern=r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})",
         confidence=0.9, priority=2, max_value=64),
]

# 领域规则：只在对应 ``domain`` 的 scope 上启用。
# 例：``deploy.*`` 规则在个人笔记场景下命中率极低但误报不少，
# 所以个人 scope 默认不带。
DOMAIN_RULES: Dict[str, List[Rule]] = {
    "engineering": [r for r in RULES if r.category in
                    ("deploy", "stack", "workflow", "tool")],
    "personal": [r for r in RULES if r.category in
                 ("preference", "constraint")],
    "support": [r for r in RULES if r.category in
                ("preference", "constraint", "fact")],
}

_CATEGORY_MAP = {
    "preference": "pref",
    "constraint": "constraint",
    "deploy": "deploy",
    "stack": "stack",
    "workflow": "workflow",
    "team": "team",
    "tool": "tool",
    "fact": "fact",
}


def rules_by_category(category: str) -> List[Rule]:
    return [r for r in RULES if r.category == category]


def active_rules(domain: str = "general") -> List[Rule]:
    """按领域取规则集。``general`` 返回全部，风险由 confidence 控制。"""
    if domain == "general":
        return sorted(RULES, key=lambda r: r.priority)
    return sorted(DOMAIN_RULES.get(domain) or RULES,
                  key=lambda r: r.priority)


def match_rules(sentence: str, domain: str = "general",
                min_confidence: float = 0.0) -> List[RuleHit]:
    """对一句文本套全部规则，返回所有命中（按 priority 排序）。

    同一句命中的多条规则**全部保留**，不去重：一句"我们用 PostgreSQL，
    每周四部署"确实产生两条独立事实。去重的职责在 claim 层（同 key 仲裁），
    不在这里 —— 这里去掉任何一条都可能导致漏报。
    """
    hits: List[RuleHit] = []
    for rule in active_rules(domain):
        for hit in rule.match_all(sentence):
            if hit.confidence < min_confidence:
                continue
            hits.append(hit)
    return hits


def rule_names() -> List[str]:
    return [r.name for r in RULES]


def rules_digest_input() -> List[Dict[str, Any]]:
    """规则集的指纹输入。

    规则改了，同一段对话就应该抽出不同的 claim。把这个指纹写进
    claim 的 ``note``，就能回答"这条记忆是哪版规则抽的"。
    """
    return sorted((r.to_dict() for r in RULES), key=lambda d: d["name"])
