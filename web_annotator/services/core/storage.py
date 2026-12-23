"""统一存储布局、元数据文件读写与自动备份.

任务根与数据集根的目录名、元数据文件名集中在本模块声明; ``TaskStorage``
与 ``DatasetStorage`` 提供按布局派生的路径与元数据文件对象, 业务模块不再
自行拼接存储常量. ``JsonFile`` 统一 JSON 元数据文件的读取与原子写入,
在覆盖旧文件前将旧版本按时间戳归档到任务根 ``__backup__/`` 下.

Callers:
    - ``server.py:lifespan`` : 装配任务根存储.
    - ``services/dataset/runtime.py:DatasetRegistry`` / ``Dataset`` : 数据集存储视图.
    - ``services/dataset/workdir.py:`` : 目录约定复用.
    - ``services/dataset/settings.py:`` / ``services/state/`` / ``services/analysis/`` /
      ``services/tagging/`` / ``routes/`` : 元数据文件读写.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from services.core.atomic import atomic_write_bytes, atomic_write_text

# 任务根层保留目录名; 任务名即任务根下的一级目录名, 不得与之冲突
BACKUP_DIRNAME = "__backup__"      # 元数据自动备份
PACKED_DIRNAME = "__packed__"      # 归档压缩包与预览
LOG_DIRNAME = "__log__"            # 运行日志
TASK_CACHE_DIRNAME = ".cache"      # 在线图源缩略图缓存
TASK_ROOT_RESERVED = frozenset({BACKUP_DIRNAME, PACKED_DIRNAME, LOG_DIRNAME})

# 数据集根层保留目录名
MAIN_DIRNAME = "main"              # 源图(筛选 / 绘制 / 裁剪输入)
MASK_DIRNAME = "mask"              # alpha mask
CROPS_DIRNAME = "crops"            # 未命名选区的裁剪输出
VIDEO_DIRNAME = "video"            # 视频存放(切帧来源, 保存帧写入 main)
CROP_META_DIRNAME = ".crops"       # 每图裁剪输出记录
WD14_META_DIRNAME = ".wd14_meta"   # WD14 推理缓存
TRASH_DIRNAME = ".trash"           # 回收站
THUMBS_DIRNAME = ".thumbnails"     # 缩略图缓存
VIDEO_CACHE_DIRNAME = ".video_cache"      # 位流帧类型分析缓存
VIDEO_COVER_DIRNAME = ".video_covers"     # 视频封面缓存
AESTHETIC_REPORT_DIRNAME = "aesthetic_report"
AESTHETIC_REPORT_FILENAME = "aesthetic_report.html"

# 数据集根内部的保留目录名: 不会被当成工作子目录或部位输出目录
RESERVED_DIR_NAMES = frozenset({
    MAIN_DIRNAME,
    MASK_DIRNAME,
    CROPS_DIRNAME,
    AESTHETIC_REPORT_DIRNAME,
    "__pycache__",
    CROP_META_DIRNAME,
    WD14_META_DIRNAME,
    TRASH_DIRNAME,
    THUMBS_DIRNAME,
    VIDEO_CACHE_DIRNAME,
    VIDEO_COVER_DIRNAME,
})

# 保留目录中不含可浏览图片的目录
NON_BROWSABLE_DIRS = RESERVED_DIR_NAMES - {MAIN_DIRNAME, CROPS_DIRNAME}

# 任务根与数据集根的元数据文件名
TASKS_FILENAME = ".annotator_tasks.json"
SETTINGS_FILENAME = ".annotator_settings.json"
STATE_FILENAME = ".annotator_state.json"
CAPTIONS_FILENAME = "captions.json"
MASK_TEMPLATES_FILENAME = ".mask_templates.json"
SORT_CACHE_FILENAME = ".semantic_sort_cache.json"
AESTHETIC_SCORES_FILENAME = ".aesthetic_scores.json"
SCORE_ITEMS_FILENAME = ".annotator_scoring.json"
SCORE_RESULTS_FILENAME = ".score_results.json"
WD14_MODEL_FILENAME = ".wd14_model.json"
TRANSLATION_CACHE_FILENAME = ".translation_cache.json"

# 每个元数据文件保留的自动备份份数
BACKUP_KEEP = 30

_TModel = TypeVar("_TModel", bound=BaseModel)


def task_storage_from_env() -> "TaskStorage":
    """按 ``ANNOTATOR_DATA_DIR`` 环境变量构造任务根存储视图.

    供无法接收应用装配依赖的模块使用; 未配置环境变量时使用仓库根下的
    ``datasets/`` 目录, 与服务器启动时的默认数据根一致.

    Returns:
        TaskStorage: 任务根存储视图.

    Callers:
        - ``services/analysis/wd14.py:Wd14Labels`` 指纹缓存读取.
    """
    raw = os.environ.get("ANNOTATOR_DATA_DIR", "").strip()
    root = Path(raw) if raw else Path(__file__).resolve().parents[3] / "datasets"
    return TaskStorage(root)


class JsonFile:
    """JSON 元数据文件: 统一读取、原子写入与写前自动备份.

    写入前比较现有内容与新内容: 内容相同时跳过写入与备份; 不同时在
    ``backup=True`` 且提供 ``storage`` 的情况下先归档旧版本, 再原子替换目标
    文件. 文件不存在时写入不产生备份.

    Attributes:
        path (Path): 目标文件绝对路径.
        storage (TaskStorage | None): 所属任务根存储, 启用备份时必填.
        backup (bool): 覆盖旧文件前是否自动归档.

    Callers:
        - ``TaskStorage`` / ``DatasetStorage`` 的元数据文件属性.
        - ``services/analysis/scoring.py:`` / ``services/dataset/`` / ``services/state/``.
    """

    def __init__(
        self,
        path: Path,
        *,
        storage: "TaskStorage | None" = None,
        backup: bool = False,
    ) -> None:
        """绑定元数据文件路径与备份策略.

        Args:
            path (Path): 目标文件路径.
            storage (TaskStorage | None): 任务根存储视图; 启用备份时必填.
            backup (bool): 覆盖旧文件前是否自动归档.

        Returns:
            None

        Raises:
            ValueError: 启用备份但未提供任务根存储.

        Callers:
            - ``services/core/storage.py:TaskStorage`` / ``DatasetStorage``
        """
        if backup and storage is None:
            raise ValueError("启用自动备份时必须提供任务根存储")
        self.path = path
        self.storage = storage
        self.backup = backup

    def exists(self) -> bool:
        """判断目标文件是否存在.

        Returns:
            bool: 文件存在时为 True.

        Callers:
            - 各元数据读写模块.
        """
        return self.path.is_file()

    def read_text(self) -> str | None:
        """读取文件文本; 文件不存在时返回 None.

        Returns:
            str | None: UTF-8 文本内容; 文件不存在时为 None.

        Raises:
            OSError: 读取失败.

        Callers:
            - ``services/core/storage.py:JsonFile.read_json`` / ``read_model`` / ``write_text``
            - ``services/dataset/settings.py:load_settings``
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
            - 各元数据读写模块.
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
            - ``services/state/tasks.py:TaskStore._load``
            - ``services/state/annotator.py:StateManager._read``
            - ``routes/crop.py:_read_crop_meta``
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
            - ``services/core/storage.py:JsonFile.write_json`` / ``write_model``
        """
        if self.backup:
            existing = self.read_text()
            if existing == text:
                return
            if existing is not None:
                if self.storage is None:
                    raise RuntimeError("启用自动备份但未绑定任务根存储")
                self.storage.backup(self.path)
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
            - 各元数据写入模块.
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
            - ``services/state/tasks.py:TaskStore._write``
            - ``services/state/annotator.py:StateManager._write``
        """
        self.write_text(model.model_dump_json(indent=indent) + "\n")


class TaskStorage:
    """任务根存储视图: 目录布局、元数据文件与自动备份.

    Attributes:
        root (Path): 任务根绝对路径.

    Callers:
        - ``server.py:lifespan``
        - ``services/state/tasks.py:TaskStore``
        - ``services/dataset/runtime.py:DatasetRegistry``
    """

    def __init__(self, root: Path) -> None:
        """绑定任务根目录.

        Args:
            root (Path): 任务根目录(如 ``datasets/``).

        Returns:
            None

        Callers:
            - ``server.py:lifespan``
            - ``services/core/storage.py:task_storage_from_env``
            - ``services/core/storage.py:TaskStorage.dataset``
        """
        self.root = root.resolve()
        self._backup_lock = threading.Lock()

    @property
    def backup_root(self) -> Path:
        """自动备份根目录.

        Returns:
            Path: ``root/__backup__``.

        Callers:
            - ``services/core/storage.py:TaskStorage.backup``
        """
        return self.root / BACKUP_DIRNAME

    @property
    def packed_dir(self) -> Path:
        """归档压缩包与预览目录.

        Returns:
            Path: ``root/__packed__``.

        Callers:
            - ``services/state/archiver.py:``
            - ``routes/tasks.py:``
        """
        return self.root / PACKED_DIRNAME

    @property
    def log_dir(self) -> Path:
        """运行日志目录.

        Returns:
            Path: ``root/__log__``.

        Callers:
            - ``server.py:lifespan``
        """
        return self.root / LOG_DIRNAME

    @property
    def cache_dir(self) -> Path:
        """任务根缓存目录(在线缩略图缓存).

        Returns:
            Path: ``root/.cache``.

        Callers:
            - ``server.py:lifespan``
        """
        return self.root / TASK_CACHE_DIRNAME

    @property
    def tasks_file(self) -> JsonFile:
        """任务清单元数据文件 ``.annotator_tasks.json``.

        Returns:
            JsonFile: 启用自动备份的任务清单文件对象.
        """
        return JsonFile(self.root / TASKS_FILENAME, storage=self, backup=True)

    @property
    def settings_file(self) -> JsonFile:
        """任务根级全局设置文件 ``.annotator_settings.json``.

        Returns:
            JsonFile: 启用自动备份的全局设置文件对象.
        """
        return JsonFile(self.root / SETTINGS_FILENAME, storage=self, backup=True)

    @property
    def translation_cache_file(self) -> JsonFile:
        """任务根共享翻译缓存 ``.translation_cache.json``.

        Returns:
            JsonFile: 启用自动备份的翻译缓存文件对象.
        """
        return JsonFile(self.root / TRANSLATION_CACHE_FILENAME, storage=self, backup=True)

    @property
    def wd14_model_file(self) -> JsonFile:
        """WD14 模型指纹缓存 ``.wd14_model.json``.

        Returns:
            JsonFile: 启用自动备份的模型指纹缓存文件对象.
        """
        return JsonFile(self.root / WD14_MODEL_FILENAME, storage=self, backup=True)

    def dataset(self, name: str) -> "DatasetStorage":
        """返回指定数据集的存储视图.

        Args:
            name (str): 数据集目录名(任务名).

        Returns:
            DatasetStorage: 数据集存储视图.

        Callers:
            - ``services/dataset/runtime.py:DatasetRegistry.ensure``
            - ``services/dataset/storage.py:scan_storage``
        """
        return DatasetStorage(self, name)

    def backup(self, path: Path) -> Path:
        """将元数据文件的当前内容按时间戳归档到 ``__backup__`` 下.

        归档目录按源文件相对任务根的路径组织, 版本文件以微秒时间戳命名并保留
        原后缀: ``__backup__/<相对路径>/<YYYYMMDD_HHMMSS_ffffff><后缀>``.
        同一源文件仅保留最近 ``BACKUP_KEEP`` 份备份, 超出部分在写入新备份后清理.

        Args:
            path (Path): 待归档的元数据文件绝对路径.

        Returns:
            Path: 新写入的备份文件路径.

        Raises:
            ValueError: 文件不在任务根下.
            OSError: 读取或写入备份失败.

        Callers:
            - ``services/core/storage.py:JsonFile.write_text``
        """
        rel = Path(os.path.abspath(path)).relative_to(self.root)
        backup_dir = self.backup_root / rel
        backup_dir.mkdir(parents=True, exist_ok=True)
        with self._backup_lock:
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


@dataclass(frozen=True)
class DatasetStorage:
    """数据集存储视图: 根目录、保留目录与数据集级元数据文件.

    Attributes:
        task (TaskStorage): 所属任务根存储.
        name (str): 数据集目录名(任务名).

    Callers:
        - ``services/core/storage.py:TaskStorage.dataset``
        - ``services/dataset/runtime.py:Dataset``
        - ``services/dataset/workdir.py:WorkDir``
        - ``routes/settings.py:`` / ``routes/crop.py:`` 等路由
    """

    task: TaskStorage
    name: str

    @property
    def root(self) -> Path:
        """数据集根目录.

        Returns:
            Path: ``task.root/name``.
        """
        return self.task.root / self.name

    @property
    def main_dir(self) -> Path:
        """源图工作目录.

        Returns:
            Path: ``root/main``.
        """
        return self.root / MAIN_DIRNAME

    @property
    def mask_dir(self) -> Path:
        """蒙版目录.

        Returns:
            Path: ``root/mask``.
        """
        return self.root / MASK_DIRNAME

    @property
    def crops_dir(self) -> Path:
        """未命名选区的裁剪输出目录.

        Returns:
            Path: ``root/crops``.
        """
        return self.root / CROPS_DIRNAME

    @property
    def crop_meta_dir(self) -> Path:
        """每图裁剪输出记录目录.

        Returns:
            Path: ``root/.crops``.
        """
        return self.root / CROP_META_DIRNAME

    @property
    def trash_dir(self) -> Path:
        """回收站目录.

        Returns:
            Path: ``root/.trash``.
        """
        return self.root / TRASH_DIRNAME

    @property
    def video_dir(self) -> Path:
        """视频目录; 可为指向外部存储的符号链接.

        Returns:
            Path: ``root/video``.
        """
        return self.root / VIDEO_DIRNAME

    @property
    def video_cache_dir(self) -> Path:
        """视频位流缓存目录.

        Returns:
            Path: ``root/.video_cache``.
        """
        return self.root / VIDEO_CACHE_DIRNAME

    @property
    def video_cover_dir(self) -> Path:
        """视频封面缓存目录.

        Returns:
            Path: ``root/.video_covers``.
        """
        return self.root / VIDEO_COVER_DIRNAME

    @property
    def thumbs_dir(self) -> Path:
        """缩略图缓存目录.

        Returns:
            Path: ``root/.thumbnails``.
        """
        return self.root / THUMBS_DIRNAME

    @property
    def settings_file(self) -> JsonFile:
        """数据集级前端设置文件 ``.annotator_settings.json``.

        Returns:
            JsonFile: 启用自动备份的数据集设置文件对象.
        """
        return JsonFile(self.root / SETTINGS_FILENAME, storage=self.task, backup=True)

    @property
    def state_file(self) -> JsonFile:
        """数据集标注状态文件 ``.annotator_state.json``.

        Returns:
            JsonFile: 启用自动备份的状态文件对象.
        """
        return JsonFile(self.root / STATE_FILENAME, storage=self.task, backup=True)

    @property
    def mask_templates_file(self) -> JsonFile:
        """蒙板模板文件 ``.mask_templates.json``.

        Returns:
            JsonFile: 启用自动备份的模板文件对象.
        """
        return JsonFile(self.root / MASK_TEMPLATES_FILENAME, storage=self.task, backup=True)

    @property
    def score_items_file(self) -> JsonFile:
        """自定义评分项定义文件 ``.annotator_scoring.json``.

        Returns:
            JsonFile: 启用自动备份的评分项定义文件对象.
        """
        return JsonFile(self.root / SCORE_ITEMS_FILENAME, storage=self.task, backup=True)

    @property
    def sort_cache_file(self) -> JsonFile:
        """语义排序缓存文件 ``.semantic_sort_cache.json``.

        Returns:
            JsonFile: 不归档旧版本的缓存文件对象.
        """
        return JsonFile(self.root / SORT_CACHE_FILENAME, storage=self.task, backup=False)

    @property
    def aesthetic_scores_file(self) -> JsonFile:
        """美学评分结果文件 ``.aesthetic_scores.json``.

        Returns:
            JsonFile: 不归档旧版本的评分结果文件对象.
        """
        return JsonFile(self.root / AESTHETIC_SCORES_FILENAME, storage=self.task, backup=False)

    @property
    def score_results_file(self) -> JsonFile:
        """评分项结果文件 ``.score_results.json``.

        Returns:
            JsonFile: 不归档旧版本的评分结果文件对象.
        """
        return JsonFile(self.root / SCORE_RESULTS_FILENAME, storage=self.task, backup=False)

    def captions_file(self, directory: Path) -> JsonFile:
        """工作目录的描述元数据文件 ``captions.json``.

        Args:
            directory (Path): 工作目录绝对路径.

        Returns:
            JsonFile: 不归档旧版本的描述文件对象.

        Callers:
            - ``services/dataset/captions.py:``
        """
        return JsonFile(directory / CAPTIONS_FILENAME, storage=self.task, backup=False)

    def crop_meta_file(self, stem: str) -> JsonFile:
        """单张源图的裁剪输出记录 ``.crops/{stem}.json``.

        Args:
            stem (str): 源图文件名 stem.

        Returns:
            JsonFile: 不归档旧版本的裁剪记录文件对象.

        Callers:
            - ``routes/crop.py:_read_crop_meta`` / ``_record_saved``
        """
        return JsonFile(self.crop_meta_dir / f"{stem}.json", storage=self.task, backup=False)
