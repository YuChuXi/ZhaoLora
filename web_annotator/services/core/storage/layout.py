"""任务根与数据集根的存储布局对象.

``TaskRoot`` 是任务根(``datasets/``)的对象: 持有任务级元数据存储对象、目录
布局与归档路径; ``DatasetLayout`` 是数据集的存储布局: 持有目录约定与数据集
级元数据存储对象. 业务模块通过 ``Dataset`` / ``TaskStore`` 取得这些对象,
不再自行拼接路径或读写 JSON 文件.

Callers:
    - ``server.py:lifespan`` : 构造任务根对象并装配到应用.
    - ``services/dataset/runtime.py:Dataset`` / `DatasetRegistry` : 数据集对象与布局.
    - ``services/dataset/storage.py:scan_storage`` : 存储占用统计.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from services.core.natural import natural_key
from services.core.storage.file import BackupArchive, JsonFile
from services.core.storage.paths import (
    AESTHETIC_REPORT_DIRNAME,
    AESTHETIC_REPORT_FILENAME,
    BACKUP_DIRNAME,
    BITSTREAM_FILENAME,
    CROPS_DIRNAME,
    CROP_META_DIRNAME,
    LOG_DIRNAME,
    MAIN_DIRNAME,
    MASK_DIRNAME,
    MASK_TEMPLATES_FILENAME,
    ONLINE_THUMB_DB_FILENAME,
    ONLINE_THUMB_FILES_DIRNAME,
    PACKED_DIRNAME,
    SCORE_ITEMS_FILENAME,
    SCORE_RESULTS_FILENAME,
    SETTINGS_FILENAME,
    SORT_CACHE_FILENAME,
    STATE_FILENAME,
    TASKS_FILENAME,
    TASK_CACHE_DIRNAME,
    THUMBS_DIRNAME,
    TRASH_DIRNAME,
    TRANSLATION_CACHE_FILENAME,
    VIDEO_CACHE_DIRNAME,
    VIDEO_COVER_DIRNAME,
    VIDEO_DIRNAME,
    WD14_MODEL_FILENAME,
    AESTHETIC_SCORES_FILENAME,
)
from services.core.storage.stores import (
    AnnotatorStateStore,
    CaptionStore,
    CropRecordStore,
    MaskTemplateStore,
    ModelFingerprintStore,
    ScoreStore,
    SettingsStore,
    TaskListStore,
    TranslationStore,
)


class TaskRoot:
    """任务根对象: 目录布局、任务级元数据存储与归档路径.

    Attributes:
        root (Path): 任务根绝对路径.
        settings (SettingsStore): 任务根全局缺省设置.
        tasks (TaskListStore): 任务清单存储.
        translation (TranslationStore): 共享翻译缓存存储.
        model_fingerprint (ModelFingerprintStore): WD14 模型指纹缓存.

    Callers:
        - ``server.py:lifespan``
        - ``services/dataset/runtime.py:DatasetRegistry``
        - ``services/state/tasks.py:TaskStore``
        - ``services/dataset/storage.py:scan_storage``
    """

    def __init__(self, root: Path) -> None:
        """绑定任务根目录并装配任务级元数据存储对象.

        Args:
            root (Path): 任务根目录(如 ``datasets/``).

        Returns:
            None

        Callers:
            - ``server.py:lifespan``
            - ``services/core/storage/layout.py:task_root_from_env``
            - ``services/dataset/storage.py:scan_storage``
        """
        self.root = root.resolve()
        self._archive = BackupArchive(self.root)
        self.settings = SettingsStore(self._file(SETTINGS_FILENAME, backup=True))
        self.tasks = TaskListStore(self._file(TASKS_FILENAME, backup=True))
        self.translation = TranslationStore(self._file(TRANSLATION_CACHE_FILENAME, backup=True))
        self.model_fingerprint = ModelFingerprintStore(self._file(WD14_MODEL_FILENAME, backup=True))

    def _file(self, filename: str, *, backup: bool) -> JsonFile:
        """构造任务根下的元数据文件对象.

        Args:
            filename (str): 文件名.
            backup (bool): 是否启用写前自动备份.

        Returns:
            JsonFile: 元数据文件对象.

        Callers:
            - ``services/core/storage/layout.py:TaskRoot.__init__``
            - ``services/core/storage/layout.py:TaskRoot.json_file``
        """
        return JsonFile(self.root / filename, archive=self._archive if backup else None)

    def json_file(self, path: Path, *, backup: bool = False) -> JsonFile:
        """构造任务根下指定路径的 JSON 文件对象.

        Args:
            path (Path): 文件绝对路径, 须位于任务根下.
            backup (bool): 是否启用写前自动备份.

        Returns:
            JsonFile: 元数据文件对象.

        Callers:
            - ``services/core/storage/layout.py:DatasetLayout`` 各元数据对象
        """
        return JsonFile(path, archive=self._archive if backup else None)

    @property
    def backup_dir(self) -> Path:
        """元数据自动备份根目录.

        Returns:
            Path: ``root/__backup__``.
        """
        return self.root / BACKUP_DIRNAME

    @property
    def packed_dir(self) -> Path:
        """归档压缩包与预览目录.

        Returns:
            Path: ``root/__packed__``.
        """
        return self.root / PACKED_DIRNAME

    @property
    def log_dir(self) -> Path:
        """运行日志目录.

        Returns:
            Path: ``root/__log__``.
        """
        return self.root / LOG_DIRNAME

    @property
    def online_cache_dir(self) -> Path:
        """在线图源缩略图缓存目录.

        Returns:
            Path: ``root/.cache``.
        """
        return self.root / TASK_CACHE_DIRNAME

    @property
    def online_thumb_db(self) -> Path:
        """在线缩略图索引数据库文件.

        Returns:
            Path: ``root/.cache/thumb_index.db``.
        """
        return self.online_cache_dir / ONLINE_THUMB_DB_FILENAME

    @property
    def online_thumb_files(self) -> Path:
        """在线缩略图字节文件目录.

        Returns:
            Path: ``root/.cache/thumb_files``.
        """
        return self.online_cache_dir / ONLINE_THUMB_FILES_DIRNAME

    def dataset(self, name: str) -> "DatasetLayout":
        """返回指定数据集的存储布局对象.

        Args:
            name (str): 数据集目录名(任务名).

        Returns:
            DatasetLayout: 数据集存储布局对象.

        Callers:
            - ``services/state/tasks.py:TaskStore.add``
            - ``services/dataset/runtime.py:DatasetRegistry.ensure``
            - ``services/dataset/storage.py:scan_storage``
        """
        return DatasetLayout(self, name)

    def dataset_dir(self, name: str) -> Path:
        """返回指定数据集的根目录.

        Args:
            name (str): 数据集目录名(任务名).

        Returns:
            Path: 数据集根目录.

        Callers:
            - ``services/state/tasks.py:TaskStore.add``
            - ``routes/tasks.py:list_tasks`` / `archive_task_route`
        """
        return self.root / name

    def list_dataset_dirs(self) -> list[Path]:
        """列出任务根下可作为数据集的一级目录.

        按名称自然序返回非隐藏的一级目录; 保留目录名与非法任务名的过滤由
        调用方按任务规则判定.

        Returns:
            list[Path]: 一级数据集候选目录列表.

        Callers:
            - ``routes/tasks.py:list_candidates``
        """
        return [
            path for path in sorted(self.root.iterdir(), key=lambda p: natural_key(p.name))
            if path.is_dir() and not path.name.startswith(".")
        ]

    def archive_path(self, base: str) -> Path:
        """返回归档压缩包路径.

        Args:
            base (str): 归档基本名(name-timestamp).

        Returns:
            Path: ``__packed__/{base}.7z``.

        Callers:
            - ``services/state/archiver.py:archive_task``
            - ``routes/tasks.py:restore_task_route``
        """
        return self.packed_dir / f"{base}.7z"

    def archive_preview_dir(self, base: str) -> Path:
        """返回归档预览缩略图目录.

        Args:
            base (str): 归档基本名(name-timestamp).

        Returns:
            Path: ``__packed__/{base}.previews``.

        Callers:
            - ``services/state/archiver.py:archive_task``
        """
        return self.packed_dir / f"{base}.previews"

    def archive_preview_path(self, base: str, filename: str) -> Path:
        """返回归档预览缩略图路径.

        Args:
            base (str): 归档基本名(name-timestamp).
            filename (str): 缩略图文件名({hash}.avif).

        Returns:
            Path: 预览缩略图文件路径.

        Callers:
            - ``routes/tasks.py:serve_archive_preview``
        """
        return self.archive_preview_dir(base) / filename


@dataclass(frozen=True)
class DatasetLayout:
    """数据集根的存储布局: 目录约定与数据集级元数据存储对象.

    本对象只负责存储位置与元数据对象构造; 运行时行为与工作目录枚举由
    ``Dataset`` 对象提供, 存储在统计扫描中直接使用本布局对象.

    Attributes:
        task (TaskRoot): 所属任务根对象.
        name (str): 数据集目录名(任务名).

    Callers:
        - ``services/core/storage/layout.py:TaskRoot.dataset``
        - ``services/dataset/runtime.py:Dataset``
        - ``services/dataset/storage.py:measure_dataset``
    """

    task: TaskRoot
    name: str

    @property
    def root(self) -> Path:
        """数据集根目录.

        Returns:
            Path: ``task.root/name``.
        """
        return self.task.dataset_dir(self.name)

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
    def aesthetic_report_dir(self) -> Path:
        """美学报告目录.

        Returns:
            Path: ``root/aesthetic_report``.
        """
        return self.root / AESTHETIC_REPORT_DIRNAME

    @property
    def aesthetic_report_file(self) -> Path:
        """美学报告 HTML 文件.

        Returns:
            Path: ``root/aesthetic_report.html``.
        """
        return self.root / AESTHETIC_REPORT_FILENAME

    def ensure_dirs(self) -> None:
        """确保数据集的基本工作目录存在.

        Returns:
            None

        Callers:
            - ``services/dataset/runtime.py:Dataset.__init__``
            - ``services/state/tasks.py:TaskStore.add``
        """
        self.main_dir.mkdir(parents=True, exist_ok=True)
        self.mask_dir.mkdir(parents=True, exist_ok=True)

    @property
    def settings(self) -> SettingsStore:
        """数据集覆盖层设置存储.

        Returns:
            SettingsStore: 数据集层设置对象(启用自动备份).
        """
        return SettingsStore(self.task.json_file(self.root / SETTINGS_FILENAME, backup=True))

    @property
    def captions(self) -> CaptionStore:
        """工作目录描述映射存储.

        Returns:
            CaptionStore: 描述映射存储对象.
        """
        return CaptionStore()

    @property
    def mask_templates(self) -> MaskTemplateStore:
        """蒙板模板存储.

        Returns:
            MaskTemplateStore: 蒙板模板存储对象(启用自动备份).
        """
        return MaskTemplateStore(
            self.task.json_file(self.root / MASK_TEMPLATES_FILENAME, backup=True)
        )

    @property
    def scoring(self) -> ScoreStore:
        """评分数据存储.

        Returns:
            ScoreStore: 评分项定义、美学分数与评分项结果存储对象.
        """
        return ScoreStore(
            items=self.task.json_file(self.root / SCORE_ITEMS_FILENAME, backup=True),
            aesthetic=self.task.json_file(self.root / AESTHETIC_SCORES_FILENAME),
            results=self.task.json_file(self.root / SCORE_RESULTS_FILENAME),
        )

    @property
    def crops(self) -> CropRecordStore:
        """裁剪记录存储.

        Returns:
            CropRecordStore: 每图裁剪输出记录存储对象.
        """
        return CropRecordStore(self.crop_meta_dir)

    @property
    def state(self) -> AnnotatorStateStore:
        """标注状态存储.

        Returns:
            AnnotatorStateStore: 标注状态存储对象(启用自动备份).
        """
        return AnnotatorStateStore(
            self.task.json_file(self.root / STATE_FILENAME, backup=True)
        )

    @property
    def sort_cache_file(self) -> JsonFile:
        """语义排序缓存文件对象.

        Returns:
            JsonFile: 不归档旧版本的排序缓存文件对象.
        """
        return self.task.json_file(self.root / SORT_CACHE_FILENAME)

    def video_bitstream_file(self, video_hash: str) -> JsonFile:
        """返回视频位流缓存文件对象.

        Args:
            video_hash (str): 视频相对路径的摘要.

        Returns:
            JsonFile: 不归档旧版本的位流缓存文件对象.

        Callers:
            - ``services/core/video_frame.py:VideoFrameStore._bitstream_file``
        """
        return self.task.json_file(self.video_cache_dir / video_hash / BITSTREAM_FILENAME)


def task_root_from_env() -> TaskRoot:
    """按 ``ANNOTATOR_DATA_DIR`` 环境变量构造任务根对象.

    供无法接收应用装配依赖的模块使用; 未配置环境变量时使用仓库根下的
    ``datasets/`` 目录, 与服务器启动时的默认数据根一致.

    Returns:
        TaskRoot: 任务根对象.

    Callers:
        - ``services/analysis/wd14.py:_model_fingerprint``
    """
    raw = os.environ.get("ANNOTATOR_DATA_DIR", "").strip()
    root = Path(raw) if raw else Path(__file__).resolve().parents[4] / "datasets"
    return TaskRoot(root)
