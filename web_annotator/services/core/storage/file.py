"""存储底层文件原语: 元数据 JSON 文件的原子读写与写前自动备份.

本模块只被存储包装对象使用; 业务模块通过 ``TaskRoot`` / ``Dataset`` 暴露的
存储对象访问元数据, 不直接操作文件.

Callers:
    - ``services/core/storage/stores.py:`` : 各元数据存储对象.
    - ``services/core/storage/layout.py:`` : 任务根与数据集布局.
    - ``services/core/video_frame.py:VideoFrameStore`` : 视频位流缓存.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from services.core.atomic import atomic_write_bytes, atomic_write_text
from services.core.storage.paths import BACKUP_DIRNAME

# 每个元数据文件保留的自动备份份数
BACKUP_KEEP = 30

_TModel = TypeVar("_TModel", bound=BaseModel)


class BackupArchive:
    """按时间戳归档元数据文件旧版本的备份器.

    归档目录按源文件相对任务根的路径组织, 版本文件以微秒时间戳命名并保留
    原后缀: ``__backup__/<相对路径>/<YYYYMMDD_HHMMSS_ffffff><后缀>``.
    同一源文件仅保留最近 ``BACKUP_KEEP`` 份, 超出部分在新备份写入后清理.

    Attributes:
        root (Path): 任务根绝对路径.

    Callers:
        - ``services/core/storage/file.py:JsonFile``
        - ``services/core/storage/layout.py:TaskRoot``
    """

    def __init__(self, root: Path) -> None:
        """绑定任务根目录.

        Args:
            root (Path): 任务根绝对路径.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:TaskRoot.__init__``
        """
        self.root = root
        self._lock = threading.Lock()

    def archive(self, path: Path) -> Path:
        """将元数据文件的当前内容按时间戳归档到 ``__backup__`` 下.

        Args:
            path (Path): 待归档的元数据文件绝对路径.

        Returns:
            Path: 新写入的备份文件路径.

        Raises:
            ValueError: 文件不在任务根下.
            OSError: 读取或写入备份失败.

        Callers:
            - ``services/core/storage/file.py:JsonFile.write_text``
        """
        rel = Path(os.path.abspath(path)).relative_to(self.root)
        backup_dir = self.root / BACKUP_DIRNAME / rel
        backup_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            dest = backup_dir / f"{stamp}{path.suffix}"
            counter = 1
            while dest.exists():
                dest = backup_dir / f"{stamp}_{counter}{path.suffix}"
                counter += 1
            atomic_write_bytes(dest, path.read_bytes())
            versions = sorted(p for p in backup_dir.iterdir() if p.is_file())
            for stale in versions[:-BACKUP_KEEP]:
                stale.unlink(missing_ok=True)
        return dest


class JsonFile:
    """JSON 元数据文件: 统一读取、原子写入与写前自动备份.

    写入前比较现有内容与新内容: 内容相同时跳过写入与备份; 内容不同且绑定
    了备份归档器时先归档旧版本, 再原子替换目标文件. 文件不存在时写入不产生
    备份.

    Attributes:
        path (Path): 目标文件绝对路径.
        archive (BackupArchive | None): 备份归档器; 为空时不备份.

    Callers:
        - ``services/core/storage/stores.py:`` : 各元数据存储对象.
        - ``services/core/storage/layout.py:`` : 任务根与数据集布局.
        - ``services/core/video_frame.py:VideoFrameStore``
    """

    def __init__(self, path: Path, *, archive: BackupArchive | None = None) -> None:
        """绑定元数据文件路径与备份归档器.

        Args:
            path (Path): 目标文件路径.
            archive (BackupArchive | None): 备份归档器; 为空时不备份.

        Returns:
            None

        Callers:
            - ``services/core/storage/stores.py:`` : 各元数据存储对象.
            - ``services/core/storage/layout.py:`` : 任务根与数据集布局.
        """
        self.path = path
        self.archive = archive

    def exists(self) -> bool:
        """判断目标文件是否存在.

        Returns:
            bool: 文件存在时为 True.

        Callers:
            - ``services/core/storage/stores.py:`` : 各元数据读取方法.
        """
        return self.path.is_file()

    def read_text(self) -> str | None:
        """读取文件文本; 文件不存在时返回 None.

        Returns:
            str | None: UTF-8 文本内容; 文件不存在时为 None.

        Raises:
            OSError: 读取失败.

        Callers:
            - ``services/core/storage/file.py:JsonFile.read_json`` / `read_model`
            - ``services/core/storage/stores.py:SettingsStore.load``
        """
        if not self.path.is_file():
            return None
        return self.path.read_text(encoding="utf-8")

    def read_json(self) -> Any:
        """读取并解析 JSON 文件; 文件不存在时返回 None.

        Returns:
            Any: 解析后的 JSON 值; 文件不存在时为 None.

        Raises:
            json.JSONDecodeError: 文件不是合法 JSON.
            OSError: 读取失败.

        Callers:
            - ``services/core/storage/stores.py:`` : 各元数据读取方法.
        """
        text = self.read_text()
        if text is None:
            return None
        return json.loads(text)

    def read_model(self, model_type: type[_TModel]) -> _TModel | None:
        """读取并按 Pydantic 模型校验 JSON 文件.

        Args:
            model_type (type[_TModel]): 目标 Pydantic 模型类.

        Returns:
            _TModel | None: 解析后的模型; 文件不存在时为 None.

        Raises:
            pydantic.ValidationError: 文件结构不符合模型.
            json.JSONDecodeError: 文件不是合法 JSON.
            OSError: 读取失败.

        Callers:
            - ``services/core/storage/stores.py:`` : 各元数据读取方法.
        """
        text = self.read_text()
        if text is None:
            return None
        return model_type.model_validate_json(text)

    def write_text(self, text: str) -> None:
        """原子写入文本, 覆盖前按策略自动备份旧版本.

        Args:
            text (str): 待写入的完整文本.

        Returns:
            None

        Raises:
            OSError: 备份或写入失败.

        Callers:
            - ``services/core/storage/file.py:JsonFile.write_json`` / `write_model`
        """
        if self.archive is not None:
            existing = self.read_text()
            if existing == text:
                return
            if existing is not None:
                self.archive.archive(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.path, text)

    def write_json(self, data: Any, *, indent: int | None = 2, sort_keys: bool = False) -> None:
        """序列化 JSON 并原子写入, 支持按时间归档旧版本.

        Args:
            data (Any): 可 JSON 序列化的数据.
            indent (int | None): 缩进宽度; None 表示紧凑输出.
            sort_keys (bool): 是否按键排序输出.

        Returns:
            None

        Raises:
            TypeError: 数据不可 JSON 序列化.
            OSError: 备份或写入失败.

        Callers:
            - ``services/core/storage/stores.py:`` : 各元数据写入方法.
        """
        text = json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=sort_keys)
        if indent is not None:
            text += "\n"
        self.write_text(text)

    def write_model(self, model: BaseModel, *, indent: int | None = 2) -> None:
        """序列化 Pydantic 模型并原子写入, 支持按时间归档旧版本.

        Args:
            model (BaseModel): 待写入的 Pydantic 模型.
            indent (int | None): 缩进宽度; None 表示紧凑输出.

        Returns:
            None

        Raises:
            OSError: 备份或写入失败.

        Callers:
            - ``services/core/storage/stores.py:`` : 各元数据写入方法.
        """
        self.write_text(model.model_dump_json(indent=indent) + "\n")
