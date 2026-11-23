"""存储占用统计的响应模型.

Callers:
    - ``services/models/__init__.py:`` : 包导出.
    - ``services/dataset/storage.py:`` : 统计结果构造.
    - ``routes/storage.py:`` : 长任务结果返回.
    - ``services/models/jobs.py:`` : 长任务结果联合类型.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class StorageItem(BaseModel):
    """类别内部的构成明细, 如「图像目录」下的各工作子目录.

    Attributes:
        name (str): 明细名称.
        size (int): 字节数.
        files (int): 常规文件数.
    """

    name: str
    size: int
    files: int


class StorageCategory(BaseModel):
    """一个存储类别的占用.

    Attributes:
        key (str): 类别标识.
        label (str): 展示名称.
        group (str): 类别归属, ``dataset`` 为数据集内部, ``root`` 为任务根.
        size (int): 字节数.
        files (int): 常规文件数.
        items (list[StorageItem]): 类别内部构成明细; 无下级构成时为空.
    """

    key: str
    label: str
    group: str
    size: int
    files: int
    items: list[StorageItem] = Field(default_factory=list)


class DatasetStorage(BaseModel):
    """单个数据集的存储占用与类别构成.

    Attributes:
        name (str): 数据集目录名.
        registered (bool): 是否已在任务清单中登记.
        total (int): 数据集总字节数.
        files (int): 常规文件总数.
        categories (list[StorageCategory]): 各分类占用, 按固定展示顺序排列.
    """

    name: str
    registered: bool
    total: int
    files: int
    categories: list[StorageCategory]


class StorageReport(BaseModel):
    """任务根与全部数据集的存储统计结果.

    Attributes:
        root (str): 任务根绝对路径.
        total (int): 任务根总字节数.
        files (int): 常规文件总数.
        scanned_at (float): 统计完成时间戳(秒).
        datasets (list[DatasetStorage]): 各数据集占用, 按总字节数降序.
        reserved (list[StorageCategory]): 任务根保留目录与文件占用.
    """

    root: str
    total: int
    files: int
    scanned_at: float
    datasets: list[DatasetStorage] = Field(default_factory=list)
    reserved: list[StorageCategory] = Field(default_factory=list)
