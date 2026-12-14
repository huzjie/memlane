"""时间工具。

全系统只认一种时间表示：**UTC 的 ISO-8601 字符串，带 ``Z`` 后缀**。

为什么不用 ``datetime`` 对象在层间传递：
- SQLite 存不了 datetime，写入前总要转一次，转换点越多越容易漏时区
- 本地时区参与计算后，"昨天"和"今天"在不同机器上差一天
- 字符串可以直接 ``ORDER BY``，索引用得上
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

MINUTE = 60
HOUR = 3600
DAY = 86400

_FMT = "%Y-%m-%dT%H:%M:%SZ"


def iso_now() -> str:
    """当前时刻，秒级精度。"""
    return datetime.now(timezone.utc).strftime(_FMT)


def parse_iso(text: str) -> datetime:
    """解析 ISO-8601。容忍 ``+00:00`` 与无时区（按 UTC 处理）。

    只容忍这两种，不做"猜格式"：猜错的代价是同一批记忆被排到错误的
    时间位置，衰减分数全错，而且不报错。
    """
    if not isinstance(text, str):
        raise ValueError("时间必须是字符串，收到 %r" % (type(text).__name__,))
    s = text.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def seconds_between(earlier: str, later: str) -> float:
    """两个 ISO 串之间的秒数差。later 早于 earlier 时返回 0。

    返回 0 而不是负数，因为唯一用途是"距今多久"，负的年龄没有意义，
    而且会让衰减公式算出 score > 1，看起来像"新记忆比刚写还新"。
    """
    delta = (parse_iso(later) - parse_iso(earlier)).total_seconds()
    return delta if delta > 0 else 0.0


def shift(iso: str, seconds: float) -> str:
    """在 ISO 串上加减秒数，返回新串。"""
    dt = parse_iso(iso) + timedelta(seconds=seconds)
    return dt.strftime(_FMT)
