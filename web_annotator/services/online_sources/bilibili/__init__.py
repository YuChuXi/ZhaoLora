"""Bilibili 来源: 底层动态/评论拉取与 SourceClient 适配器.

本子包聚合 B 站源的全部实现: ``client``(底层动态/评论拉取、图片代理)、
``models``(动态与评论数据模型)、``source``(实现 ``SourceClient`` 的适配器,
含动态图源 ``BilibiliSource``、视频源 ``BilibiliVideoSource`` 与评论图源
``BilibiliCommentSource``)。

Callers:
    - ``services/online_sources/__init__.py:`` (注册)
    - ``routes/online_sources.py:`` (图片代理)
"""

from services.online_sources.bilibili.client import (
    fetch_bili_bytes,
    fetch_dynamics,
    resolve_record,
)
from services.online_sources.bilibili.models import DynamicRecord
from services.online_sources.bilibili.source import (
    BilibiliCommentSource,
    BilibiliSource,
    BilibiliVideoSource,
)

__all__ = [
    "BilibiliCommentSource",
    "BilibiliSource",
    "BilibiliVideoSource",
    "DynamicRecord",
    "fetch_bili_bytes",
    "fetch_dynamics",
    "resolve_record",
]
