"""规范 JSON 与稳定哈希。

三件事必须一起做，缺一条缓存就失效：

1. ``sort_keys=True``      —— dict 插入顺序与语义无关
2. ``separators=(",",":")``—— 默认的 ``, `` / ``: `` 会多出空格
3. ``ensure_ascii=False``  —— 中文被转义成 ``\\u4e2d``，字节数差 4 倍

任何一条放松，同一份内容会算出两个哈希，而且肉眼看 prompt 完全一样，
排查成本极高。所以这里只提供这一个入口，不许别处直接 ``json.dumps``。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    """把任意 JSON 兼容对象序列化成唯一的字符串表示。"""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_fallback,
    )


def _fallback(obj: Any) -> Any:
    """不可序列化对象一律降到 repr。

    宁可哈希不稳定也不要抛异常：哈希失配的后果是"删不掉旧记录"，
    抛异常的后果是整个写入流程中断、用户丢掉这次交互。
    """
    try:
        return obj.to_dict()          # type: ignore[attr-defined]
    except AttributeError:
        return repr(obj)


def stable_hash(obj: Any, salt: str = "") -> str:
    """16 字节前缀的十六进制摘要。足够避免碰撞，又不至于太长。"""
    payload = (salt + "\x1f" if salt else "") + canonical_json(obj)
    return hashlib.blake2b(payload.encode("utf-8"), digest_size=16).hexdigest()


def stable_hash_uint32(text: str) -> int:
    """给分桶用的小整数哈希。

    **不要用内置 ``hash()``**：Python 3.3+ 对 str 做了每进程随机化
    （``PYTHONHASHSEED``），跨进程分桶结果不同。表现是"重启后同一条记忆
    落到另一个桶"，召回率随进程启动次数波动 —— 极难复现。
    """
    digest = hashlib.blake2b(text.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, "big")
