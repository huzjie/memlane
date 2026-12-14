"""消解器 —— 把"看起来不同的值"归一到同一个规范形。

三个必须做的事，每个都对应一种"记忆系统看起来坏了"的现象：

1. **同义词归一**：``PG`` / ``Postgres`` / ``PostgreSQL`` / ``pgsql``
   必须是同一个值。否则每条说法都成了新事实，claim 层不断 supersede，
   历史里塞满语义相同的四代。

2. **值形状归一**：``周四`` / ``星期四`` / ``礼拜四`` / ``Thursday``
   归一成 ``thursday``。数字/布尔同理（``1``、``true``、``开`` → ``on``）。

3. **指代消解**：``那把 PostgreSQL 迁过去`` 里的"那"指向什么？
   做法很保守：只在上一句的 claim 结果里找**同类 key** 的前值。
   找不到就不抽 —— 猜错的指代会把事实记错，比没记住糟糕得多。

注意：归一化必须**确定性且可逆地可解释**。``canonical_value`` 返回
规范形，``shape_note`` 记录"从什么归一到什么"，写进 claim.note。
用户问"为什么它认为是 thursday"，答案就在那里。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..contract.canon import canonical_json

_SPLIT_RE = re.compile(r"(?<=[。！？!?；;\n])")
# 注意：这里**不能**用变长 look-behind（``(?<=(?:a|bb))``），Python 的
# re 只支持定长断言，编译期就抛 PatternError。改用"先整体替换再切"的方式，
# 反正缩写保护本来就是字符串替换，不需要正则。
_ABBREV_RE = None


def split_sentences(text: str) -> List[str]:
    """切句。保留标点，因为语气词参与否定判断。

    先保护英文缩写里的点（``e.g.`` / ``i.e.``），再按中文句末标点切，
    最后把超长的"句子"按逗号二次切分 —— 中文里一逗到底很常见，
    不切的话一条 to-do 清单会变成一个 200 字的"句子"，规则匹配时
    值会被吃进下一件事。
    """
    if not text:
        return []
    guard = text.replace("e.g.", "e\u0001g\u0001").replace("i.e.", "i\u0001e\u0001")
    parts = [p.strip() for p in _SPLIT_RE.split(guard) if p.strip()]
    out: List[str] = []
    for p in parts:
        p = p.replace("e\u0001g\u0001", "e.g.").replace("i\u0001e\u0001", "i.e.")
        if len(p) <= 90:
            out.append(p)
            continue
        # 长句按逗号二分，但只切一次，避免把从句切碎
        pieces = re.split(r"(?<=[，,])", p)
        buf = ""
        for piece in pieces:
            if len(buf) + len(piece) > 90 and buf:
                out.append(buf.strip())
                buf = piece
            else:
                buf += piece
        if buf.strip():
            out.append(buf.strip())
    return out


_DAY_WORDS = {
    "周一": "monday", "星期一": "monday", "礼拜一": "monday",
    "mon": "monday", "monday": "monday",
    "周二": "tuesday", "星期二": "tuesday", "礼拜二": "tuesday",
    "tue": "tuesday", "tuesday": "tuesday",
    "周三": "wednesday", "星期三": "wednesday", "礼拜三": "wednesday",
    "wed": "wednesday", "wednesday": "wednesday",
    "周四": "thursday", "星期四": "thursday", "礼拜四": "thursday",
    "thu": "thursday", "thursday": "thursday",
    "周五": "friday", "星期五": "friday", "礼拜五": "friday",
    "fri": "friday", "friday": "friday",
    "周六": "saturday", "星期六": "saturday", "礼拜六": "saturday",
    "sat": "saturday", "saturday": "saturday",
    "周日": "sunday", "周天": "sunday", "星期日": "sunday",
    "星期天": "sunday", "礼拜天": "sunday",
    "sun": "sunday", "sunday": "sunday",
    # 非具体星期几的窗口。``weekend`` / ``workday`` 是同一维度上的取值，
    # 必须归一，否则同一句「周末不许上线」抽两次会得到两个不同的值，
    # 仲裁层认为它们是两条互相取代的事实，日志里看起来很脏。
    "周末": "weekend", "双休": "weekend", "weekend": "weekend",
    "工作日": "workday", "weekday": "workday", "weekdays": "workday",
    "节假日": "holiday", "假期": "holiday", "holiday": "holiday",
}

_DB_WORDS = {
    "pg": "postgresql", "pgsql": "postgresql", "postgres": "postgresql",
    "postgresql": "postgresql", "mysql": "mysql",
    "mariadb": "mariadb", "sqlite": "sqlite", "sqlite3": "sqlite",
    "oracle": "oracle", "mongodb": "mongodb", "mongo": "mongodb",
    "redis": "redis", "clickhouse": "clickhouse", "duckdb": "duckdb",
    "tidb": "tidb",
}

_BOOL_WORDS = {
    "on": "on", "开启": "on", "打开": "on", "启用": "on", "开": "on",
    "true": "on", "yes": "on", "是": "on", "1": "on",
    "off": "off", "关闭": "off", "关": "off", "禁用": "off",
    "false": "off", "no": "off", "否": "off", "0": "off",
}

_GENERIC_SYNONYMS = {
    "ts": "typescript", "tsx": "typescript", "typescript": "typescript",
    "js": "javascript", "javascript": "javascript",
    "py": "python", "python3": "python", "python": "python",
    "golang": "go",
    "vscode": "vs code", "vs code": "vs code",
}

# 语言名归一。存 BCP-47 主语言标签而不是中文名，
# 因为下游要把这个值直接塞进 prompt 或 OpenAI 的 language 字段。
_LANG_WORDS = {
    "中文": "zh", "简体中文": "zh", "汉语": "zh", "普通话": "zh",
    "chinese": "zh", "zh": "zh", "zh-cn": "zh", "zh_cn": "zh",
    "繁体中文": "zh-hant", "zh-tw": "zh-hant",
    "英文": "en", "英语": "en", "english": "en", "en": "en", "en-us": "en",
    "日语": "ja", "japanese": "ja", "ja": "ja",
    "韩语": "ko", "korean": "ko", "ko": "ko",
}

# 时区名归一。IANA 名字是唯一不会歧义的形式：
# ``北京时间`` 在不同人嘴里可能指 UTC+8 也可能指"本地时间"，
# 存成 Asia/Shanghai 之后，下游 zoneinfo 能直接算。
_TZ_WORDS = {
    "北京时间": "Asia/Shanghai", "中国时间": "Asia/Shanghai",
    "东八区": "Asia/Shanghai", "utc+8": "Asia/Shanghai",
    "utc+08": "Asia/Shanghai", "asia/shanghai": "Asia/Shanghai",
    "美东时间": "America/New_York", "美西时间": "America/Los_Angeles",
    "america/new_york": "America/New_York",
    "america/los_angeles": "America/Los_Angeles",
    "utc": "UTC", "gmt": "UTC",
}

# 通知渠道归一。存在 ``wecom`` 而不是 ``企业微信``，
# 是为了让桥接层能直接按这个值路由。
_CHANNEL_WORDS = {
    "企业微信": "wecom", "企微": "wecom", "wecom": "wecom",
    "微信": "wechat", "wechat": "wechat",
    "飞书": "feishu", "lark": "feishu", "feishu": "feishu",
    "钉钉": "dingtalk", "dingtalk": "dingtalk",
    "邮件": "email", "email": "email", "mail": "email",
    "短信": "sms", "sms": "sms",
    "电话": "phone", "phone": "phone", "call": "phone",
    "slack": "slack", "teams": "teams",
}


@dataclass
class CanonResult:
    value: Any
    note: str = ""

    @property
    def changed(self) -> bool:
        return bool(self.note)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").strip().lower()
    s = s.replace("星期", "周").replace("礼拜", "周")
    return re.sub(r"\s+", " ", s)


def value_shape(value: Any) -> str:
    """值的形状分类。用于决定归一策略，也用于检索时的粗过滤。"""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, (list, tuple)):
        return "list"
    if isinstance(value, dict):
        return "map"
    if value is None:
        return "null"
    s = str(value).strip()
    if re.fullmatch(r"周[一二三四五六日天]", s) or s.lower() in _DAY_WORDS:
        return "weekday"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return "date"
    if re.fullmatch(r"\d{1,2}:\d{2}", s):
        return "time"
    if re.fullmatch(r"\d+(\.\d+)?%", s):
        return "percent"
    return "text"


def canonical_value(value: Any, lexicon: Optional["Lexicon"] = None
                    ) -> CanonResult:
    """归一化一个值。"""
    shape = value_shape(value)
    if shape in ("bool", "number", "list", "map", "null"):
        # 结构化值不做文本归一，只做 JSON 规范化保证可比较
        return CanonResult(value, "" if not isinstance(value, str) else "")

    raw = str(value).strip()
    low = _norm(raw)

    # 「周二或周四」「周三、周五」这类复合说法：取**最后一个**。
    # 理由和 Extractor 里同 key 取最后一次命中一致 ——
    # 中文口语的列举往往是"先说旧值、后说新值"（"本来是周二，后来改成周四"），
    # 取最后一个更接近用户最后的意图。
    if re.search(r"[或、/和]", low) and len(low) > 2:
        parts = [p.strip() for p in re.split(r"[或、/和]", low) if p.strip()]
        if len(parts) > 1:
            last = parts[-1]
            if last in _DAY_WORDS:
                canon = _DAY_WORDS[last]
                return CanonResult(canon, "%s → %s（复合说法取最后一项）"
                                   % (raw, canon))

    if lexicon is not None:
        hit = lexicon.lookup(low)
        if hit:
            return CanonResult(hit, "词表：%s → %s" % (raw, hit))

    if low in _DAY_WORDS:
        canon = _DAY_WORDS[low]
        return CanonResult(canon,
                           "" if canon == raw else "%s → %s" % (raw, canon))
    m = re.fullmatch(r"(?:每|本)?(周[一二三四五六日天])", low)
    if m and m.group(1) in _DAY_WORDS:
        canon = _DAY_WORDS[m.group(1)]
        return CanonResult(canon, "%s → %s" % (raw, canon))
    if low in _DB_WORDS:
        canon = _DB_WORDS[low]
        return CanonResult(canon,
                           "" if canon == raw else "%s → %s" % (raw, canon))
    if low in _BOOL_WORDS:
        canon = _BOOL_WORDS[low]
        return CanonResult(_BOOL_WORDS[canon], "%s → %s (布尔)" % (raw, canon))
    if low in _GENERIC_SYNONYMS:
        canon = _GENERIC_SYNONYMS[low]
        return CanonResult(canon,
                           "" if canon == raw else "%s → %s" % (raw, canon))
    # 语言 / 时区 / 渠道：三张小的封闭词表，命中即归一。
    # 放在 _GENERIC_SYNONYMS 之后，保证用户自定义 Lexicon 优先级最高。
    for table, label in ((_LANG_WORDS, "语言"), (_TZ_WORDS, "时区"),
                         (_CHANNEL_WORDS, "渠道")):
        if low in table:
            canon = table[low]
            return CanonResult(canon, "%s → %s（%s归一）" % (raw, canon, label))
    if re.fullmatch(r"\d+", low):
        return CanonResult(int(low), "%s → %d (整数)" % (raw, int(low)))
    # 中文标点统一成半角，便于后续比较
    cleaned = low.replace("，", ",").replace("；", ";").replace("　", " ")
    return CanonResult(cleaned, "" if cleaned == raw else "%s → %s" % (raw, cleaned))


class Lexicon:
    """用户自定义术语表。

    为什么需要：``release`` / ``上线`` / ``发版`` / ``cut a release``
    在同一个团队里是同一件事。内置规则不可能穷举每个团队的叫法，
    所以让用户维护一张小表。

    表存在 SQLite 里（``lexicon`` 表），按 tenant 隔离 ——
    不同客户的"发版"含义可能完全不同。
    """

    def __init__(self, mapping: Optional[Dict[str, str]] = None,
                 db: Any = None, tenant: str = "") -> None:
        self._map: Dict[str, str] = {}
        self.db = db
        self.tenant = tenant
        for k, v in (mapping or {}).items():
            self.add(k, v, persist=False)
        if db is not None and tenant:
            self.reload()

    def add(self, term: str, canon: str, weight: float = 1.0,
            persist: bool = True) -> None:
        t = _norm(term)
        c = _norm(canon)
        if not t or not c:
            return
        self._map[t] = c
        if persist and self.db is not None:
            with self.db.tx() as conn:
                conn.execute(
                    "INSERT INTO lexicon (tenant, term, canon, weight) "
                    "VALUES (?,?,?,?) ON CONFLICT(tenant, term) "
                    "DO UPDATE SET canon=excluded.canon, "
                    "weight=excluded.weight", (self.tenant, t, c, float(weight)))

    def remove(self, term: str) -> bool:
        t = _norm(term)
        existed = self._map.pop(t, None) is not None
        if self.db is not None:
            with self.db.tx() as conn:
                conn.execute("DELETE FROM lexicon WHERE tenant=? AND term=?",
                             (self.tenant, t))
        return existed

    def reload(self) -> None:
        if self.db is None:
            return
        rows = self.db.query(
            "SELECT term, canon FROM lexicon WHERE tenant=?", (self.tenant,))
        self._map = {r["term"]: r["canon"] for r in rows}

    def lookup(self, term: str) -> Optional[str]:
        return self._map.get(_norm(term))

    def items(self) -> List[Tuple[str, str]]:
        return sorted(self._map.items())

    def to_dict(self) -> Dict[str, str]:
        return dict(self._map)

    @property
    def size(self) -> int:
        return len(self._map)


_PRONOUNS = ("它", "这个", "那个", "这", "那", "上述", "前面说的")


def resolve_pronouns(sentence: str, recent: Iterable[Any]) -> str:
    """把句子开头的代词替换成上一轮同类的具体值。

    ``recent`` 是一组 ``Claim``（或任何有 ``key.key`` 与 ``value`` 的对象），
    按时间倒序传入。

    实现刻意简单：只在**句子开头**做替换，且要求代词后紧跟动词短语能对上。
    原因：中文代词指代消解的准确率在无上下文时也就 70% 左右，而抽错一条
    claim 的破坏力远大于漏抽。所以宁可"解不出就不解"。

    返回替换后的句子；解不出则原样返回。
    """
    if not sentence:
        return sentence
    head = sentence[:6]
    if not any(head.startswith(p) for p in _PRONOUNS):
        return sentence
    candidates = list(recent)
    if not candidates:
        return sentence

    # 找句子里的动词，用它的类别去匹配 recnet claim 的 key 前缀
    verb_hint = ""
    for kw, prefix in (("迁", "stack"), ("部署", "deploy"), ("改", "stack"),
                       ("换", "stack"), ("用", "stack"), ("发布", "deploy")):
        if kw in sentence:
            verb_hint = prefix
            break
    if not verb_hint:
        return sentence

    for c in candidates:
        key = getattr(getattr(c, "key", None), "key", "")
        if key.startswith(verb_hint + "."):
            value = getattr(c, "value", "")
            for p in _PRONOUNS:
                if sentence.startswith(p):
                    return "%s → %s" % (value, sentence[len(p):].lstrip(" ，,"))
    return sentence


def value_fingerprint(value: Any) -> str:
    """值的指纹，用于快速判等。"""
    return canonical_json(value)


def merge_evidence(existing: List[str], new: List[str],
                   cap: int = 20) -> List[str]:
    """证据合并：去重 + 保序 + 截断。

    截断保留**最近的**（列表尾部），因为追责通常问"最近一次是谁说的"。
    """
    out: List[str] = []
    seen = set()
    for item in list(existing) + list(new):
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out[-cap:]
