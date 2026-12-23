"""数据集对象与按名注册表.

``Dataset`` 是数据集的统一对象: 工作目录枚举、目录约定、元数据存储对象与
运行时服务全部由本对象提供; 路由与服务只持有本对象, 不再访问存储布局或
自行拼接路径.

Callers:
    - ``server.py:`` 按需构建
    - ``routes/deps.py:`` 按请求路径解析
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from services.analysis.sort_cache import SemanticSortCache
from services.core.natural import natural_key
from services.core.storage import (
    DatasetLayout,
    DatasetSettings,
    NON_BROWSABLE_DIRS,
    RESERVED_DIR_NAMES,
    TaskRoot,
    VIDEO_DIRNAME,
)
from services.core.thumbnailer import Thumbnailer
from services.core.video_frame import VideoFrameStore
from services.dataset.crop import CropStore
from services.dataset.workdir import WorkDir, count_images, resolve_under
from services.state.annotator import StateManager
from services.state.mask import MaskStore

if TYPE_CHECKING:
    from services.analysis.similarity import ColorIndex
    from services.core.jobs import JobManager


class Dataset:
    """一个已登记任务的数据集对象.

    数据集根下的目录约定、工作目录枚举、元数据存储对象与运行时服务全部由
    本对象承担; 路由与服务只持有本对象.

    Attributes:
        thumbnailer (Thumbnailer): 缩略图管理器.
        state (StateManager): 标注选中与回收站状态.
        sort_cache (SemanticSortCache): 语义排序缓存.
        settings (DatasetSettings): 数据集设置(全局 + 覆盖层的合并视图).
        captions (CaptionStore): 各工作目录的描述映射存储.
        mask_templates (MaskTemplateStore): 蒙板模板存储.
        scoring (ScoreStore): 评分项定义与评分结果存储.
        crops (CropStore): 裁剪输出目录与每图裁剪记录.
        masks (MaskStore): 蒙板文件存储.
        state_store (AnnotatorStateStore): 标注状态文件存储.
        color_index (ColorIndex | None): 色调索引, 首次相似图查询时构建.
        settings_lock (asyncio.Lock): 数据集设置合并写入锁.

    Callers:
        - ``services/dataset/runtime.py:DatasetRegistry.ensure``
        - ``routes/deps.py:DatasetDep``
    """

    def __init__(self, layout: DatasetLayout, thumbnail_size: int) -> None:
        """打开数据集并装配元数据存储与运行时服务.

        Args:
            layout (DatasetLayout): 数据集存储布局.
            thumbnail_size (int): 缩略图长边尺寸.

        Returns:
            None

        Callers:
            - ``services/dataset/runtime.py:Dataset.open``
        """
        layout.ensure_dirs()
        self._layout = layout
        self.state_store = layout.state
        self.settings = DatasetSettings(layout.task.settings, layout.settings)
        self.captions = layout.captions
        self.mask_templates = layout.mask_templates
        self.scoring = layout.scoring
        self.crops = CropStore(layout)
        self.masks = MaskStore(layout.mask_dir)
        self.thumbnailer = Thumbnailer(layout, size=thumbnail_size)
        self.state = StateManager(self)
        self.sort_cache = SemanticSortCache(layout.sort_cache_file)
        self.color_index: ColorIndex | None = None
        self.settings_lock = asyncio.Lock()

    @classmethod
    def open(cls, layout: DatasetLayout, thumbnail_size: int) -> "Dataset":
        """打开数据集, 确保 ``main/`` 与 ``mask/`` 存在.

        Args:
            layout (DatasetLayout): 数据集存储布局.
            thumbnail_size (int): 缩略图长边尺寸.

        Returns:
            Dataset: 已就绪的数据集对象.

        Raises:
            FileNotFoundError: 数据集根目录不存在.

        Callers:
            - ``services/dataset/runtime.py:DatasetRegistry.ensure``
        """
        if not layout.root.is_dir():
            raise FileNotFoundError(f"目录不存在: {layout.root}")
        return cls(layout, thumbnail_size)

    @property
    def name(self) -> str:
        """任务名(即数据集根目录名).

        Returns:
            str: 数据集名.
        """
        return self._layout.name

    @property
    def root(self) -> Path:
        """数据集根目录.

        Returns:
            Path: 数据集根的绝对路径.
        """
        return self._layout.root

    @property
    def task_root(self) -> TaskRoot:
        """所属任务根对象.

        Returns:
            TaskRoot: 任务根对象, 持有全局设置与任务级元数据存储.
        """
        return self._layout.task

    @property
    def main_dir(self) -> Path:
        """main 图像目录.

        Returns:
            Path: ``root/main``.
        """
        return self._layout.main_dir

    @property
    def video_dir(self) -> Path:
        """视频目录.

        Returns:
            Path: ``root/video``; 可为指向外部存储的符号链接.
        """
        return self._layout.video_dir

    @property
    def video_cover_dir(self) -> Path:
        """视频封面缓存目录.

        Returns:
            Path: ``root/.video_covers``.
        """
        return self._layout.video_cover_dir

    @property
    def trash_dir(self) -> Path:
        """回收站目录.

        Returns:
            Path: ``root/.trash``.
        """
        return self._layout.trash_dir

    @property
    def aesthetic_report_file(self) -> Path:
        """美学报告 HTML 文件.

        Returns:
            Path: ``root/aesthetic_report.html``.
        """
        return self._layout.aesthetic_report_file

    def has_aesthetic_report(self) -> bool:
        """判断美学报告文件是否存在.

        Returns:
            bool: 报告文件存在时为 True.

        Callers:
            - ``routes/tasks.py:list_tasks``
        """
        return self.aesthetic_report_file.is_file()

    def video_frames(self) -> VideoFrameStore:
        """构造绑定本数据集的视频帧服务.

        Returns:
            VideoFrameStore: 视频帧读取/保存与位流缓存服务.

        Callers:
            - ``routes/video.py:_stores``
        """
        return VideoFrameStore(self._layout)

    def trash_path(self, rel: str) -> Path:
        """把数据集根相对路径解析为回收站内同结构的绝对路径.

        Args:
            rel (str): 相对数据集根的路径.

        Returns:
            Path: 回收站内绝对路径.

        Raises:
            ValueError: 路径为空、绝对路径或越出回收站.

        Callers:
            - ``routes/images.py:_resolve_image``
            - ``services/dataset/listing.py:build_items``
        """
        return resolve_under(self.trash_dir, rel)

    def is_reserved_dir(self, name: str) -> bool:
        """判断目录名是否为数据集保留名或视频目录.

        Args:
            name (str): 目录名.

        Returns:
            bool: 保留名或视频目录时为 True.

        Callers:
            - ``routes/crop.py:_out_dir_for``
        """
        lowered = name.lower()
        return lowered in RESERVED_DIR_NAMES or lowered == VIDEO_DIRNAME

    def work_dirs(self) -> list[WorkDir]:
        """列出含图片的一级工作子目录, ``main`` 置顶.

        Returns:
            list[WorkDir]: 工作目录列表; 根目录自身不作为工作目录列出.

        Callers:
            - ``routes/images.py:list_dirs``
            - ``routes/caption.py:dirs``
            - ``routes/ready.py:dirs``
            - ``routes/dedupe.py:dirs``
            - ``routes/tag_stats.py:dirs``
            - ``routes/tagging.py:dirs``
            - ``routes/scoring.py:dirs``
            - ``services/state/archiver.py:archive_task``
            - ``routes/tasks.py:list_tasks``
        """
        out: list[WorkDir] = []
        for p in sorted(self.root.iterdir(), key=lambda p: natural_key(p.name)):
            if not p.is_dir() or p.name.startswith(".") or p.name in NON_BROWSABLE_DIRS:
                continue
            if p.name == "main" or count_images(p):
                out.append(WorkDir(self, p.name))
        if not any(w.name == "main" for w in out) and self.main_dir.is_dir():
            out.append(WorkDir(self, "main"))
        out.sort(key=lambda w: (w.name != "main", natural_key(w.name)))
        return out

    def work_dir(self, name: str | None) -> WorkDir:
        """解析一级工作子目录名, 空则 ``main``.

        Args:
            name (str | None): 目录名; 空或 ``.`` 视作 ``main``.

        Returns:
            WorkDir: 对应工作目录对象.

        Raises:
            ValueError: 名称非法或目录不存在.

        Callers:
            - ``routes/online_sources.py:search`` / `download` / `undownload` /
              `batch_start` / `regenerate_captions` / `refresh_metadata`
            - ``routes/images.py:similar_images``
        """
        raw = (name or "main").strip().replace("\\", "/").strip("/")
        if not raw or raw == ".":
            raw = "main"
        if "/" in raw or raw.startswith(".") or raw in NON_BROWSABLE_DIRS:
            raise ValueError(f"非法目录: {name}")
        work = WorkDir(self, raw)
        if not work.path.is_dir():
            raise ValueError(f"目录不存在: {raw}")
        return work

    def resolve(self, rel: str) -> Path:
        """把数据集根相对路径解析为绝对路径.

        Args:
            rel (str): 相对数据集根的路径, 如 ``main/foo.png``.

        Returns:
            Path: 规范化绝对路径.

        Raises:
            ValueError: 路径为空、绝对路径或越出数据集根.

        Callers:
            - ``routes/deps.py:resolve_path``
            - ``routes/images.py:`` / ``routes/scoring.py:``
        """
        return resolve_under(self.root, rel)

    def work_of(self, rel: str) -> WorkDir:
        """返回数据集根相对路径所属的工作目录.

        Args:
            rel (str): 相对数据集根的路径, 如 ``main/foo.png``.

        Returns:
            WorkDir: 路径首段对应的工作目录; 路径不含子目录时为数据集根
                ``WorkDir(self, ".")``.

        Callers:
            - ``routes/crop.py:get_crop_state``
            - ``routes/caption.py:delete_many``
        """
        parts = Path(rel.replace("\\", "/")).parts
        return WorkDir(self, parts[0] if len(parts) > 1 else ".")

    def select(self, names: list[str] | None) -> list[WorkDir]:
        """把选中目录名解析为工作目录对象; 未知名跳过.

        Args:
            names (list[str] | None): 目录名列表.

        Returns:
            list[WorkDir]: 命中的工作目录; 名称为空时返回空列表.

        Callers:
            - ``routes/caption.py:list_images`` / `start`
            - ``routes/tag_stats.py:stats`` / `clean` / `batch_edit` / `check` /
              `embedding_query` / `concept_query`
            - ``routes/tagging.py:start``
            - ``routes/scoring.py:start``
        """
        available = {w.name: w for w in self.work_dirs()}
        out: list[WorkDir] = []
        for name in names or []:
            work = available.get((name or "").strip())
            if work is not None:
                out.append(work)
        return out

    def select_or_main(self, names: list[str] | None) -> list[WorkDir]:
        """按名取工作目录; 名称为空时回落到 ``main``.

        Args:
            names (list[str] | None): 目录名列表.

        Returns:
            list[WorkDir]: 命中的工作目录; 全未命中时为 ``[main]``.

        Callers:
            - ``routes/images.py:list_images``
            - ``routes/annotations.py:select_all`` / `get_state`
            - ``routes/dedupe.py:scan_duplicates`` / `apply_delete`
        """
        return self.select(names) or [self.work_dir("main")]

    def image_count(self) -> int:
        """统计全部工作目录内的图片总数.

        Returns:
            int: 各工作目录图片数之和.

        Callers:
            - ``services/state/archiver.py:archive_task``
            - ``routes/tasks.py:list_tasks``
        """
        return sum(count_images(w.path) for w in self.work_dirs())

class DatasetRegistry:
    """按需缓存数据集对象.

    ``ensure`` 为协程且内部跨 ``await``, 用实例 ``asyncio.Lock`` 串行化,
    并发请求同一数据集时不会重复创建数据集对象与重复提交缩略图任务.

    Attributes:
        task_root (TaskRoot): 任务根对象.
        thumbnail_size (int): 缩略图长边尺寸.
        job_manager (JobManager | None): 全局任务管理器.
        by_name (dict[str, Dataset]): 已加载数据集对象.
        settings_lock (asyncio.Lock): 全局缺省层设置合并写入锁.

    Callers:
        - ``server.py:lifespan`` (初始化挂载到 ``app.state.datasets``)
        - ``server.py:dataset_thumb`` 等路由经 ``ensure`` 按需加载
        - ``routes/tasks.py:`` 预览等经 ``ensure`` 访问
    """

    def __init__(
        self,
        task_root: TaskRoot,
        thumbnail_size: int = 1280,
        job_manager: "JobManager | None" = None,
    ) -> None:
        """绑定任务根对象与运行时参数.

        Args:
            task_root (TaskRoot): 任务根对象.
            thumbnail_size (int): 缩略图长边像素数.
            job_manager (JobManager | None): 全局任务管理器.

        Returns:
            None

        Callers:
            - ``server.py:lifespan``
        """
        self.task_root = task_root
        self.thumbnail_size = thumbnail_size
        self.job_manager = job_manager
        self.by_name: dict[str, Dataset] = {}
        self._lock = asyncio.Lock()
        self.settings_lock = asyncio.Lock()

    def get(self, name: str) -> Dataset | None:
        """按名取已加载数据集.

        Args:
            name (str): 任务名.

        Returns:
            Dataset | None: 已加载的数据集对象.
        """
        return self.by_name.get(name)

    def names(self) -> list[str]:
        """已加载任务名列表.

        Returns:
            list[str]: 按自然序排列的任务名.
        """
        return sorted(self.by_name.keys(), key=natural_key)

    async def ensure(self, name: str) -> Dataset:
        """若尚未加载则打开 ``{task_root}/{name}`` 并缓存, 同时提交缩略图填充任务.

        声明为协程: 内部经 ``_submit_thumb_fill`` → ``JobManager.submit`` 提交
        后台任务, 后者要求事件循环上下文. 整个"检查-创建-提交"临界区由
        实例 ``asyncio.Lock`` 串行化, 并发调用只创建一次.

        Args:
            name (str): 任务名.

        Returns:
            Dataset: 数据集对象.

        Callers:
            - ``server.py:bind_dataset_middleware``
            - ``server.py:dataset_thumb``
            - ``routes/scoring.py:results``
            - ``routes/images.py:similar_images``
            - ``routes/tasks.py:list_tasks`` / `add_task`
            - ``routes/online_sources.py:download``
        """
        async with self._lock:
            existing = self.by_name.get(name)
            if existing is not None:
                return existing
            dataset = Dataset.open(self.task_root.dataset(name), self.thumbnail_size)
            self.by_name[name] = dataset
            if self.job_manager is not None:
                await _submit_thumb_fill(self.job_manager, name, dataset.thumbnailer)
            return dataset


async def _submit_thumb_fill(jobs: JobManager, dataset: str, thumb: Thumbnailer) -> None:
    """通过 JobManager 提交后台缩略图填充任务.

    Args:
        jobs (JobManager): 全局长任务管理器.
        dataset (str): 任务名.
        thumb (Thumbnailer): 缩略图管理器.

    Callers:
        - ``services/dataset/runtime.py:DatasetRegistry.ensure``
    """
    from services.models.jobs import JobSnapshot as Snap

    def run(emit: Callable[[Snap], None]) -> None:
        """工作线程: 统计并补齐缺失缩略图.

        Args:
            emit (Callable[[Snap], None]): 进度发射回调.
        """
        total = thumb.count_images()
        emit(Snap(
            status="running", kind="thumbnail", dataset=dataset,
            job_id="", done=0, total=total,
        ))
        ok = thumb.fill_missing()
        emit(Snap(
            status="done", kind="thumbnail", dataset=dataset,
            job_id="", done=ok, total=total,
        ))

    await jobs.submit(
        kind="thumbnail",
        group=f"thumb_{dataset}",
        dataset=dataset,
        run=run,
    )
