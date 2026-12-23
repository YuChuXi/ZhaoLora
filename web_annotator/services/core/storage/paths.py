"""存储布局常量: 任务根与数据集根的保留目录名与元数据文件名.

全部业务模块不得自行拼接存储路径或重复声明文件名; 目录与文件的位置由
``TaskRoot`` / ``DatasetLayout`` 及其元数据存储对象派生.

Callers:
    - ``services/core/storage/file.py:`` : 备份目录约定.
    - ``services/core/storage/layout.py:`` : 任务根与数据集布局.
    - ``services/core/storage/stores.py:`` : 元数据存储对象.
    - ``services/core/thumbnailer.py`` / ``services/state/archiver.py`` 等: 目录名判定.
"""

# 任务根层保留目录名; 任务名即任务根下的一级目录名, 不得与之冲突
BACKUP_DIRNAME = "__backup__"      # 元数据自动备份
PACKED_DIRNAME = "__packed__"      # 归档压缩包与预览
LOG_DIRNAME = "__log__"            # 运行日志
TASK_CACHE_DIRNAME = ".cache"      # 在线图源缩略图缓存
TASK_ROOT_RESERVED = frozenset({BACKUP_DIRNAME, PACKED_DIRNAME, LOG_DIRNAME})

# 任务根缓存内的在线缩略图文件
ONLINE_THUMB_DB_FILENAME = "thumb_index.db"
ONLINE_THUMB_FILES_DIRNAME = "thumb_files"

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
BITSTREAM_FILENAME = "bitstream.json"
