"""工作目录图片的排序元数据: 发布时间与评分.

Callers:
    - ``services/dataset/listing.py:`` : 统一图片列表.
"""

from __future__ import annotations

import json

from services.core.storage import JsonFile
from services.dataset.workdir import WorkDir
from services.online_sources.framework.base import SOURCES
from services.online_sources.framework.base import file_stem as source_file_stem


def posted_at_index(work: WorkDir) -> dict[str, str]:
    """收集工作目录下各在线来源 meta 目录的发布时间索引.

    meta JSON 按帖子 pid 命名 (``.{来源}_meta/{pid}.json``), 经来源注册的
    ``file_stem`` 映射换算为下载文件 stem 后建立索引.

    Args:
        work (WorkDir): 工作目录.

    Returns:
        dict[str, str]: 下载文件 stem -> ISO8601 发布时间; 无发布时间的帖子不在
            索引中, 个别损坏文件按缺失处理, 不中断列表.

    Callers:
        - ``services/dataset/listing.py:build_items``
    """
    index: dict[str, str] = {}
    for name, src in SOURCES.items():
        meta_dir = work.path / src.meta_subdir
        if not meta_dir.is_dir():
            continue
        for meta_file in meta_dir.glob("*.json"):
            try:
                data = JsonFile(meta_file, backup=False).read_json()
            except (OSError, json.JSONDecodeError):
                # meta 损坏视为缺失, 列表接口继续而非中断
                continue
            posted_at = data.get("posted_at", "")
            if posted_at:
                index[source_file_stem(name, meta_file.stem)] = posted_at
    return index


def image_scores(scores: dict[str, dict[str, float]], rel: str) -> dict[str, float]:
    """取出单张图片在各评分项上的分值.

    Args:
        scores (dict[str, dict[str, float]]): 评分项 key -> ``{相对路径: 分数}``.
        rel (str): 图片相对数据集根的路径.

    Returns:
        dict[str, float]: 只包含已算出该图分值的评分项.

    Callers:
        - ``services/dataset/listing.py:build_items``
    """
    return {key: values[rel] for key, values in scores.items() if rel in values}
