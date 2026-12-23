"""工作目录 ``captions.json`` 的读写.

Callers:
    - ``services/analysis/caption.py:`` : 描述任务.
    - ``services/dataset/listing.py:`` : 描述视图列表.
    - ``services/ready.py:`` : 训练集导出.
    - ``routes/caption.py:`` : 描述页删除.
"""

from __future__ import annotations

import json

from services.core.storage import JsonFile


def load_captions(file: JsonFile) -> dict[str, list[str]]:
    """读取工作目录的 ``captions.json``.

    Args:
        file (JsonFile): 工作目录描述元数据文件对象.

    Returns:
        dict[str, list[str]]: 文件名的描述列表; 文件不存在时为空字典.

    Callers:
        - ``services/analysis/caption.py:run_caption``
        - ``services/dataset/listing.py:build_items``
        - ``services/ready.py:subdir_mask_stats``
        - ``routes/caption.py:delete_many``
    """
    text = file.read_text()
    if text is None:
        return {}
    data = json.loads(text)
    return {str(name): [str(c) for c in captions] for name, captions in data.items()}


def write_captions(file: JsonFile, data: dict[str, list[str]]) -> None:
    """把完整的描述映射写入工作目录的 ``captions.json``.

    键按文件名排序后整体原子写入, 使文件内容稳定且不会出现半截结果. 并行分发时
    调用方须持有该目录的写入锁, 由内存映射整体写入, 避免并发读-改-写互相覆盖.

    Args:
        file (JsonFile): 工作目录描述元数据文件对象.
        data (dict[str, list[str]]): 文件名 → 描述列表的完整映射.

    Returns:
        None

    Callers:
        - ``services/analysis/caption.py:run_caption``
        - ``routes/caption.py:delete_many``
    """
    ordered = {key: data[key] for key in sorted(data)}
    file.write_json(ordered, indent=2)
