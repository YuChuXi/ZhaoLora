"""蒙板模板持久化 —— 按数据集存为 ``.mask_templates.json``(图案以 base64 PNG 嵌入 JSON).

模板为标注辅助素材, 与单张图片/蒙板无关, 归属整个数据集, 文件路径与原子写入
由统一存储模块的 ``DatasetStorage.mask_templates_file`` 提供.

Callers:
    - ``routes/alpha_paint.py:get_templates``
    - ``routes/alpha_paint.py:set_templates``
"""

from __future__ import annotations

from services.core.storage import DatasetStorage


def load_templates(storage: DatasetStorage) -> list[dict]:
    """读取数据集模板; 文件不存在或字段缺失时返回空列表.

    Args:
        storage (DatasetStorage): 数据集存储视图.

    Returns:
        list[dict]: 模板项列表(含 slot/w/h/value/image_b64), 无模板时为空.

    Raises:
        OSError: 文件存在但无法读取.
        JSONDecodeError: 文件已损坏(非合法 JSON).

    Callers:
        - ``routes/alpha_paint.py:get_templates``
    """
    data = storage.mask_templates_file.read_json()
    if data is None:
        return []
    templates = data.get("templates", [])
    return templates if isinstance(templates, list) else []


def save_templates(storage: DatasetStorage, templates: list[dict]) -> None:
    """原子写入数据集模板(先写临时文件再替换, 避免中断产生半成品).

    Args:
        storage (DatasetStorage): 数据集存储视图.
        templates (list[dict]): 模板项全量列表(≤10).

    Raises:
        OSError: 无法写入.

    Callers:
        - ``routes/alpha_paint.py:set_templates``
    """
    storage.mask_templates_file.write_json({"templates": templates}, indent=None)