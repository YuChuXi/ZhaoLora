"""在线来源帖子元数据文件 ``.{来源}_meta/{pid}.json`` 的统一存储对象.

每个来源在下载目录下有一个 meta 子目录, 文件按帖子 pid 命名. 本对象封装
目录拼接与 JSON 读写, 下载、重生成标注、发布时间索引与年份标签注入共用.

Callers:
    - ``services/online_sources/framework/base.py:SourceClient._write_meta``
    - ``services/online_sources/framework/media.py:regenerate_captions``
    - ``services/dataset/image_meta.py:posted_at_index``
    - ``services/tagging/clean.py:_lookup_year_tag``
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from services.core.natural import natural_key
from services.core.storage.file import JsonFile
from services.models.booru import BooruPost


class OnlineMetaStore:
    """一个来源在下载目录下的帖子元数据存储.

    Attributes:
        directory (Path): 该来源的 meta 子目录 (``工作目录/.{来源}_meta``).

    Callers:
        - ``services/online_sources/framework/base.py:SourceClient._write_meta``
        - ``services/online_sources/framework/media.py:regenerate_captions``
        - ``services/dataset/image_meta.py:posted_at_index``
    """

    def __init__(self, work_dir: Path, meta_subdir: str) -> None:
        """绑定下载目录与来源 meta 子目录名.

        Args:
            work_dir (Path): 下载目录(工作目录或数据集根).
            meta_subdir (str): 来源 meta 子目录名 (如 ``.danbooru_meta``).

        Returns:
            None

        Callers:
            - ``services/online_sources/framework/base.py:SourceClient._write_meta``
            - ``services/online_sources/framework/media.py:regenerate_captions``
            - ``services/dataset/image_meta.py:posted_at_index``
        """
        self.directory = work_dir / meta_subdir

    def path(self, pid: str) -> Path:
        """返回指定帖子的元数据文件路径.

        Args:
            pid (str): 帖子 ID.

        Returns:
            Path: 元数据文件路径.

        Callers:
            - ``services/online_sources/framework/media.py:remove_download``
            - ``services/online_sources/meta.py:OnlineMetaStore.write``
        """
        return self.directory / f"{pid}.json"

    def write(self, pid: str, post: BooruPost) -> None:
        """写入一条帖子元数据.

        Args:
            pid (str): 帖子 ID, 作为 JSON 文件名.
            post (BooruPost): 待写入的帖子元数据.

        Returns:
            None

        Callers:
            - ``services/online_sources/framework/base.py:SourceClient._write_meta``
        """
        JsonFile(self.path(pid)).write_text(
            post.model_dump_json(exclude={"key"}, indent=2) + "\n"
        )

    def files(self) -> list[Path]:
        """列出该来源的全部帖子元数据文件.

        Returns:
            list[Path]: 按文件名自然序排列的 JSON 文件; 目录不存在时为空列表.

        Callers:
            - ``services/online_sources/framework/media.py:regenerate_captions``
            - ``services/dataset/image_meta.py:posted_at_index``
        """
        if not self.directory.is_dir():
            return []
        return sorted(self.directory.glob("*.json"), key=lambda path: natural_key(path.name))

    def read(self, path: Path) -> Any:
        """读取一个帖子元数据文件.

        Args:
            path (Path): 元数据文件路径.

        Returns:
            Any: 解析后的 JSON 值.

        Raises:
            OSError: 读取失败.
            json.JSONDecodeError: 文件不是合法 JSON.

        Callers:
            - ``services/online_sources/framework/media.py:regenerate_captions``
        """
        return JsonFile(path).read_json()

    def read_optional(self, path: Path) -> Any | None:
        """读取帖子元数据, 文件损坏或不可读时返回 None.

        列表、发布时间索引等批量读取场景将个别损坏文件视为缺失, 不中断其余
        文件的处理.

        Args:
            path (Path): 元数据文件路径.

        Returns:
            Any | None: 解析后的 JSON 值; 读取失败或文件损坏时为 None.

        Callers:
            - ``services/dataset/image_meta.py:posted_at_index``
        """
        try:
            return self.read(path)
        except (OSError, json.JSONDecodeError):
            return None

    @staticmethod
    def find_post(directory: Path, stem: str) -> dict | None:
        """在目录下任意来源 meta 子目录中按 stem 查找帖子元数据.

        Args:
            directory (Path): 包含 ``.*_meta`` 子目录的目录.
            stem (str): 下载文件 stem, 对应 meta 文件名 stem.

        Returns:
            dict | None: 帖子元数据; 无匹配文件、文件损坏或根节点不是对象时
                为 None.

        Callers:
            - ``services/tagging/clean.py:_lookup_year_tag``
        """
        meta_file = next(directory.glob(f".*_meta/{stem}.json"), None)
        if meta_file is None:
            return None
        try:
            data = JsonFile(meta_file).read_json()
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None
