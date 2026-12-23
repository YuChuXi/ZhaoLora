"""数据集与任务根的存储分类与占用统计.

按用途把数据集根的磁盘占用归入互斥类别, 保证同一字节只计入一个类别:
全部工作子目录与根目录图片同属「图像目录」, 各子目录占用作为该类别明细;
蒙版、裁剪输出、回收站、缩略图、WD14 缓存、训练缓存、裁剪记录、视频、
视频缓存、数据集元数据与根目录文件分别统计. 训练缓存指训练框架写在图像目录
内的 ``cache/<模型名>/`` 与 ``latents_cache/``, 与图像素材分离并计入可清理.
任务根层把归档、运行日志、在线图源缩略图缓存、元数据备份、任务根文件与数据集
分开统计, 未登记目录同样列出.

存储布局由 ``services/core/storage/`` 的 ``TaskRoot`` / ``DatasetLayout`` 提供,
本模块只负责磁盘占用统计.

Callers:
    - ``routes/storage.py:`` : 全局存储扫描长任务.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from services.core.natural import natural_key
from services.core.storage import (
    AESTHETIC_REPORT_DIRNAME,
    AESTHETIC_REPORT_FILENAME,
    BACKUP_DIRNAME,
    CROP_META_DIRNAME,
    CROPS_DIRNAME,
    LOG_DIRNAME,
    MASK_DIRNAME,
    PACKED_DIRNAME,
    TASK_CACHE_DIRNAME,
    THUMBS_DIRNAME,
    TRASH_DIRNAME,
    VIDEO_CACHE_DIRNAME,
    VIDEO_COVER_DIRNAME,
    VIDEO_DIRNAME,
    WD14_META_DIRNAME,
    DatasetLayout,
    TaskRoot,
)
from services.dataset.workdir import IMAGE_EXTS
from services.models.storage import DatasetStorage, StorageCategory, StorageItem, StorageReport

# 训练框架写在图像目录内的缓存: diffusion-pipe 为 ``cache/<模型名>/``,
# sd-scripts 的磁盘 latent 缓存目录为 ``latents_cache/``
_TRAIN_CACHE_DIRNAME = "cache"
_LATENTS_CACHE_DIRNAME = "latents_cache"

# 工作子目录与根目录图片同属图像用途, 子目录名只作为类别明细
_IMAGES: tuple[str, str] = ("images", "图像目录")

# 数据集内部固定目录到类别的映射
_FIXED_DIRS: dict[str, tuple[str, str]] = {
    MASK_DIRNAME: ("mask", "蒙版"),
    CROPS_DIRNAME: ("crops", "裁剪输出"),
    CROP_META_DIRNAME: ("crop_meta", "裁剪记录"),
    TRASH_DIRNAME: ("trash", "回收站"),
    THUMBS_DIRNAME: ("thumbnails", "缩略图缓存"),
    VIDEO_DIRNAME: ("video", "视频"),
    VIDEO_CACHE_DIRNAME: ("video_cache", "视频缓存"),
    VIDEO_COVER_DIRNAME: ("video_cache", "视频缓存"),
}

# 数据集类别的展示顺序
_CATEGORY_ORDER = (
    "images",
    "mask",
    "crops",
    "trash",
    "thumbnails",
    "wd14",
    "train_cache",
    "crop_meta",
    "video",
    "video_cache",
    "meta",
    "root_files",
    "other",
)

# 任务根保留项的展示顺序与名称
_RESERVED_ORDER = ("packed", "logs", "cache", "backup", "root_files", "other")
_RESERVED_LABELS: dict[str, str] = {
    "packed": "归档",
    "logs": "运行日志",
    "cache": "在线缩略图缓存",
    "backup": "元数据备份",
    "root_files": "任务根文件",
    "other": "其他",
}


@dataclass
class _Usage:
    """单个类别的累计占用.

    Attributes:
        size (int): 字节数.
        files (int): 常规文件数.
    """

    size: int = 0
    files: int = 0


@dataclass
class _ScanContext:
    """一次分类遍历的共享状态.

    Attributes:
        visited (set[str]): 已遍历目录的真实路径集合, 阻断符号链接环.
        wd14 (_Usage): WD14 缓存累加器.
        train_cache (_Usage): 训练缓存累加器.
        train_items (dict[str, _Usage]): 训练缓存内各模型目录的占用.
    """

    visited: set[str] = field(default_factory=set)
    wd14: _Usage = field(default_factory=_Usage)
    train_cache: _Usage = field(default_factory=_Usage)
    train_items: dict[str, _Usage] = field(default_factory=dict)


def _entry_name(prefix: str, name: str) -> str:
    """拼接类别明细名称.

    Args:
        prefix (str): 上级名称; 空字符串表示数据集根.
        name (str): 当前名称.

    Returns:
        str: ``prefix/name``; ``prefix`` 为空时返回 ``name``.

    Callers:
        - ``services/dataset/storage.py:_walk``
        - ``services/dataset/storage.py:_walk_train_cache``
    """
    return f"{prefix}/{name}" if prefix else name


def _add_file(path: str, usage: _Usage) -> None:
    """把单个文件的 ``lstat`` 大小与文件数计入累加器.

    Args:
        path (str): 文件路径.
        usage (_Usage): 累加器.

    Callers:
        - ``services/dataset/storage.py:_walk``
        - ``services/dataset/storage.py:_walk_train_cache``
        - ``services/dataset/storage.py:_collect``
    """
    stat = os.stat(path, follow_symlinks=False)
    usage.size += stat.st_size
    usage.files += 1


def _walk_train_cache(path: str, ctx: _ScanContext, prefix: str) -> None:
    """按模型子目录分别累加训练缓存.

    diffusion-pipe 在 ``cache/`` 下按模型名建目录, 目录内为 latent、文本嵌入、
    分桶元数据与迭代顺序; 每个模型目录单独记为训练缓存的明细项.

    Args:
        path (str): ``cache`` 目录路径.
        ctx (_ScanContext): 遍历共享状态.
        prefix (str): 上级名称, 通常是工作子目录名.

    Callers:
        - ``services/dataset/storage.py:_walk``
        - ``services/dataset/storage.py:measure_dataset``
    """
    real = os.path.realpath(path)
    if real in ctx.visited:
        return
    ctx.visited.add(real)
    with os.scandir(real) as entries:
        for entry in entries:
            item = _Usage()
            if entry.is_dir(follow_symlinks=False) or (
                entry.is_symlink() and os.path.isdir(entry.path)
            ):
                _walk(Path(entry.path), item, ctx, prefix)
                name = _entry_name(prefix, entry.name)
            else:
                _add_file(entry.path, item)
                name = _entry_name(prefix, _TRAIN_CACHE_DIRNAME)
            bucket = ctx.train_items.setdefault(name, _Usage())
            bucket.size += item.size
            bucket.files += item.files
            ctx.train_cache.size += item.size
            ctx.train_cache.files += item.files


def _walk(path: Path, usage: _Usage, ctx: _ScanContext, prefix: str) -> None:
    """递归累加目录内常规文件的占用.

    ``.wd14_meta`` 子目录整体计入 WD14 缓存; ``cache/`` 与 ``latents_cache/``
    视为训练框架缓存, 从图像素材中剥离; 指向目录的符号链接按真实路径递归,
    已访问的真实路径不再重复遍历, 因此指向同一目标的多条链接只计一次.

    Args:
        path (Path): 待遍历目录.
        usage (_Usage): 当前类别累加器.
        ctx (_ScanContext): 遍历共享状态.
        prefix (str): 所属工作子目录名; 数据集根为空字符串.

    Raises:
        OSError: 目录读取失败, 由任务层直接上报错误.

    Callers:
        - ``services/dataset/storage.py:_walk`` (递归子目录)
        - ``services/dataset/storage.py:_walk_train_cache``
        - ``services/dataset/storage.py:_collect``
        - ``services/dataset/storage.py:measure_dataset``
        - ``services/dataset/storage.py:scan_storage``
    """
    real = os.path.realpath(path)
    if real in ctx.visited:
        return
    ctx.visited.add(real)
    with os.scandir(real) as entries:
        for entry in entries:
            is_directory = entry.is_dir(follow_symlinks=False) or (
                entry.is_symlink() and os.path.isdir(entry.path)
            )
            if not is_directory:
                _add_file(entry.path, usage)
            elif entry.name == WD14_META_DIRNAME:
                _walk(Path(entry.path), ctx.wd14, ctx, prefix)
            elif entry.name == _TRAIN_CACHE_DIRNAME:
                _walk_train_cache(entry.path, ctx, prefix)
            elif entry.name == _LATENTS_CACHE_DIRNAME:
                item = ctx.train_items.setdefault(
                    _entry_name(prefix, _LATENTS_CACHE_DIRNAME), _Usage()
                )
                _walk(Path(entry.path), item, ctx, prefix)
                ctx.train_cache.size += item.size
                ctx.train_cache.files += item.files
            else:
                _walk(Path(entry.path), usage, ctx, prefix)


def _collect(path: str, usage: _Usage, ctx: _ScanContext, prefix: str) -> None:
    """把单个一级条目计入指定类别.

    Args:
        path (str): 条目绝对路径.
        usage (_Usage): 类别累加器.
        ctx (_ScanContext): 遍历共享状态.
        prefix (str): 类别明细名称, 通常为工作子目录名.

    Callers:
        - ``services/dataset/storage.py:measure_dataset``
        - ``services/dataset/storage.py:scan_storage``
    """
    if os.path.isdir(path):
        _walk(Path(path), usage, ctx, prefix)
        return
    _add_file(path, usage)


def _is_directory(entry: os.DirEntry[str]) -> bool:
    """判断目录项是否为目录, 跟随符号链接.

    Args:
        entry (os.DirEntry[str]): 目录项.

    Returns:
        bool: 普通目录或指向目录的符号链接为 True.

    Callers:
        - ``services/dataset/storage.py:_classify_root_entry``
        - ``services/dataset/storage.py:scan_storage``
    """
    return entry.is_dir(follow_symlinks=False) or (
        entry.is_symlink() and os.path.isdir(entry.path)
    )


def _classify_root_entry(entry: os.DirEntry[str]) -> tuple[str, str, str | None]:
    """把数据集根的一级条目映射到用途类别.

    工作子目录与根目录图片统一归入「图像目录」, 并返回子目录名作为类别明细;
    其余目录按用途归类, 不按目录名拆成并列类别.

    Args:
        entry (os.DirEntry[str]): 数据集根的一级目录项.

    Returns:
        tuple[str, str, str | None]: ``(类别标识, 展示名称, 明细名称)``;
        明细名称为 None 表示该类别不再细分.

    Callers:
        - ``services/dataset/storage.py:measure_dataset``
    """
    name = entry.name
    if _is_directory(entry):
        fixed = _FIXED_DIRS.get(name)
        if fixed is not None:
            return (*fixed, None)
        if name == WD14_META_DIRNAME:
            return ("wd14", "WD14 缓存", None)
        if name.startswith(".") or name in ("__pycache__", AESTHETIC_REPORT_DIRNAME):
            return ("other", "其他", None)
        return (*_IMAGES, name)
    if name.startswith(".") or name == AESTHETIC_REPORT_FILENAME:
        return ("meta", "数据集元数据", None)
    if Path(name).suffix.lower() in IMAGE_EXTS:
        return (*_IMAGES, "(根目录)")
    return ("root_files", "根目录文件", None)


def _category_sort_key(key: str) -> int:
    """返回类别的固定展示序号.

    Args:
        key (str): 类别标识.

    Returns:
        int: 类别在展示顺序中的序号; 未知类别排在末尾.

    Callers:
        - ``services/dataset/storage.py:measure_dataset``
    """
    return _CATEGORY_ORDER.index(key) if key in _CATEGORY_ORDER else len(_CATEGORY_ORDER)


def measure_dataset(layout: DatasetLayout, registered: bool) -> DatasetStorage:
    """统计单个数据集根下各类别的占用.

    Args:
        layout (DatasetLayout): 数据集存储布局.
        registered (bool): 是否已在任务清单中登记.

    Returns:
        DatasetStorage: 数据集总占用与按类别拆分的占用.

    Raises:
        OSError: 目录读取失败.

    Callers:
        - ``services/dataset/storage.py:scan_storage``
    """
    name = layout.name
    root = layout.root
    buckets: dict[str, _Usage] = {}
    items: dict[str, dict[str, _Usage]] = {}
    labels: dict[str, str] = {}
    ctx = _ScanContext()
    with os.scandir(root) as iterator:
        entries = sorted(iterator, key=lambda entry: natural_key(entry.name))
    for entry in entries:
        if _is_directory(entry) and entry.name == _TRAIN_CACHE_DIRNAME:
            labels.setdefault("train_cache", "训练缓存")
            _walk_train_cache(entry.path, ctx, "")
            continue
        if _is_directory(entry) and entry.name == _LATENTS_CACHE_DIRNAME:
            labels.setdefault("train_cache", "训练缓存")
            item = ctx.train_items.setdefault(_LATENTS_CACHE_DIRNAME, _Usage())
            _walk(Path(entry.path), item, ctx, "")
            ctx.train_cache.size += item.size
            ctx.train_cache.files += item.files
            continue
        key, label, item_name = _classify_root_entry(entry)
        labels.setdefault(key, label)
        usage = _Usage()
        _collect(entry.path, usage, ctx, item_name or "")
        total = buckets.setdefault(key, _Usage())
        total.size += usage.size
        total.files += usage.files
        if item_name is not None:
            item = items.setdefault(key, {}).setdefault(item_name, _Usage())
            item.size += usage.size
            item.files += usage.files
    if ctx.wd14.files:
        total = buckets.setdefault("wd14", _Usage())
        total.size += ctx.wd14.size
        total.files += ctx.wd14.files
        labels.setdefault("wd14", "WD14 缓存")
    if ctx.train_cache.files:
        total = buckets.setdefault("train_cache", _Usage())
        total.size += ctx.train_cache.size
        total.files += ctx.train_cache.files
        labels.setdefault("train_cache", "训练缓存")
        items["train_cache"] = ctx.train_items

    categories = [
        StorageCategory(
            key=key,
            label=labels[key],
            group="dataset",
            size=usage.size,
            files=usage.files,
            items=[
                StorageItem(name=item_name, size=item.size, files=item.files)
                for item_name, item in sorted(
                    items.get(key, {}).items(),
                    key=lambda pair: (-pair[1].size, natural_key(pair[0])),
                )
            ],
        )
        for key, usage in sorted(buckets.items(), key=lambda pair: _category_sort_key(pair[0]))
    ]
    return DatasetStorage(
        name=name,
        registered=registered,
        total=sum(category.size for category in categories),
        files=sum(category.files for category in categories),
        categories=categories,
    )


def scan_storage(
    task_root: TaskRoot,
    registered_names: set[str],
    *,
    progress: Callable[[str, int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> StorageReport:
    """统计任务根与全部数据集的存储占用.

    遍历任务根一级条目: 已知保留目录单独统计, 其余非隐藏目录按数据集统计,
    任务根文件与隐藏杂项归入保留项. 每开始一个数据集调用一次 ``progress``.

    Args:
        task_root (TaskRoot): 任务根对象.
        registered_names (set[str]): 任务清单中已登记的数据集名.
        progress (Callable[[str, int, int], None] | None): 进度回调
            ``(当前数据集名, 已完成数, 总数)``.
        cancelled (Callable[[], bool] | None): 取消检查回调, 返回 True 时停止扫描.

    Returns:
        StorageReport: 汇总结果; 取消时仅含已扫描部分.

    Raises:
        OSError: 目录读取失败.

    Callers:
        - ``routes/storage.py:scan``
    """
    root = task_root.root
    reserved_usage: dict[str, _Usage] = {}
    dataset_entries: list[os.DirEntry[str]] = []
    with os.scandir(root) as iterator:
        entries = sorted(iterator, key=lambda entry: natural_key(entry.name))
    for entry in entries:
        name = entry.name
        if _is_directory(entry) and name == PACKED_DIRNAME:
            key = "packed"
        elif _is_directory(entry) and name == LOG_DIRNAME:
            key = "logs"
        elif _is_directory(entry) and name == TASK_CACHE_DIRNAME:
            key = "cache"
        elif _is_directory(entry) and name == BACKUP_DIRNAME:
            key = "backup"
        elif _is_directory(entry) and not name.startswith("."):
            dataset_entries.append(entry)
            continue
        elif _is_directory(entry):
            key = "other"
        else:
            key = "root_files"
        usage = reserved_usage.setdefault(key, _Usage())
        # 保留项内部的一切占用都归入该保留项, 不向数据集类别拆分
        _collect(entry.path, usage, _ScanContext(wd14=usage, train_cache=usage), "")

    datasets: list[DatasetStorage] = []
    total = len(dataset_entries)
    for index, entry in enumerate(dataset_entries):
        if cancelled is not None and cancelled():
            break
        datasets.append(
            measure_dataset(task_root.dataset(entry.name), entry.name in registered_names)
        )
        if progress is not None:
            progress(entry.name, index + 1, total)
    if progress is not None and (cancelled is None or not cancelled()):
        progress("", len(datasets), total)
    datasets.sort(key=lambda item: item.total, reverse=True)

    reserved = [
        StorageCategory(
            key=key,
            label=_RESERVED_LABELS[key],
            group="root",
            size=usage.size,
            files=usage.files,
        )
        for key, usage in sorted(
            reserved_usage.items(),
            key=lambda item: _RESERVED_ORDER.index(item[0]),
        )
    ]
    return StorageReport(
        root=str(root),
        total=sum(dataset.total for dataset in datasets) + sum(item.size for item in reserved),
        files=sum(dataset.files for dataset in datasets) + sum(item.files for item in reserved),
        scanned_at=time.time(),
        datasets=datasets,
        reserved=reserved,
    )
