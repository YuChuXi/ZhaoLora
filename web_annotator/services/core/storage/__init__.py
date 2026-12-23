"""统一存储抽象: 目录布局、元数据存储对象与自动备份.

公共入口:
    - ``TaskRoot`` : 任务根对象, 持有任务级元数据对象、目录布局与归档路径.
    - ``DatasetLayout`` : 数据集的存储布局, 由 ``Dataset`` 持有.
    - ``task_root_from_env`` : 无法接收装配依赖的模块按环境变量构造任务根.

Callers:
    - ``server.py`` / ``services/dataset/`` / ``services/state/`` /
      ``services/analysis/`` / ``services/tagging/`` / ``routes/``
"""

from services.core.storage.layout import DatasetLayout, TaskRoot, task_root_from_env
from services.core.storage.paths import (
    AESTHETIC_REPORT_DIRNAME,
    AESTHETIC_REPORT_FILENAME,
    BACKUP_DIRNAME,
    CROPS_DIRNAME,
    CROP_META_DIRNAME,
    LOG_DIRNAME,
    MAIN_DIRNAME,
    MASK_DIRNAME,
    NON_BROWSABLE_DIRS,
    PACKED_DIRNAME,
    RESERVED_DIR_NAMES,
    TASKS_FILENAME,
    TASK_CACHE_DIRNAME,
    TASK_ROOT_RESERVED,
    THUMBS_DIRNAME,
    TRASH_DIRNAME,
    VIDEO_CACHE_DIRNAME,
    VIDEO_COVER_DIRNAME,
    VIDEO_DIRNAME,
    WD14_META_DIRNAME,
)
from services.core.storage.stores import (
    BUILTIN_SCORE_ITEMS,
    AnnotatorStateStore,
    CaptionStore,
    CropRecordStore,
    DatasetSettings,
    MaskTemplateStore,
    ModelFingerprintStore,
    ScoreStore,
    SettingsStore,
    TaskListStore,
    TranslationStore,
)

__all__ = [
    "AESTHETIC_REPORT_DIRNAME",
    "AESTHETIC_REPORT_FILENAME",
    "BACKUP_DIRNAME",
    "BUILTIN_SCORE_ITEMS",
    "CROPS_DIRNAME",
    "CROP_META_DIRNAME",
    "LOG_DIRNAME",
    "MAIN_DIRNAME",
    "MASK_DIRNAME",
    "NON_BROWSABLE_DIRS",
    "PACKED_DIRNAME",
    "RESERVED_DIR_NAMES",
    "TASKS_FILENAME",
    "TASK_CACHE_DIRNAME",
    "TASK_ROOT_RESERVED",
    "THUMBS_DIRNAME",
    "TRASH_DIRNAME",
    "VIDEO_CACHE_DIRNAME",
    "VIDEO_COVER_DIRNAME",
    "VIDEO_DIRNAME",
    "WD14_META_DIRNAME",
    "AnnotatorStateStore",
    "CaptionStore",
    "CropRecordStore",
    "DatasetLayout",
    "DatasetSettings",
    "MaskTemplateStore",
    "ModelFingerprintStore",
    "ScoreStore",
    "SettingsStore",
    "TaskListStore",
    "TaskRoot",
    "TranslationStore",
    "task_root_from_env",
]
