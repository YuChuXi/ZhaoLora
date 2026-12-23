"""
裁剪网格配置 —— 仅供前端拉取同步；吸附匹配逻辑在 crop.js.
"""

from __future__ import annotations

from pathlib import Path

from services.core.natural import natural_key
from services.core.storage import (
    RESERVED_DIR_NAMES,
    VIDEO_DIRNAME,
    CropRecordStore,
    DatasetLayout,
)
from services.models import CropImageState, CropMatchConfig, CropSavedItem

SIDE_MIN = 512
SIDE_MAX = 1536 * 2
SIDE_STEP = 128
ZOOM_BUCKETS = [1.0, 1.5, 2.0, 2.5, 3.0, 4.0]
MAX_OUTPUT_PIXELS = 1536 * 1536


def match_config() -> CropMatchConfig:
    """返回边长网格与 zoom 列表.

    Returns:
        CropMatchConfig: 含 side_min / side_max / side_step / zooms / max_output_pixels 的配置.

    Callers:
        - ``routes/crop.py:get_candidates``
    """
    return CropMatchConfig(
        side_min=SIDE_MIN,
        side_max=SIDE_MAX,
        side_step=SIDE_STEP,
        zooms=list(ZOOM_BUCKETS),
        max_output_pixels=MAX_OUTPUT_PIXELS,
    )


def clamp_target_size(tw: int, th: int) -> tuple[int, int]:
    """保存时限制输出尺寸, 不重做吸附.

    超出 ``MAX_OUTPUT_PIXELS`` 时按比例缩放, 并夹到 ``SIDE_MAX`` 以内.

    Args:
        tw (int): 期望输出宽度.
        th (int): 期望输出高度.

    Returns:
        tuple[int, int]: 实际写入的 ``(width, height)``.

    Callers:
        - ``routes/crop.py:save_crops``
    """
    tw = max(1, min(int(tw), SIDE_MAX))
    th = max(1, min(int(th), SIDE_MAX))
    if tw * th <= MAX_OUTPUT_PIXELS:
        return tw, th
    scale = (MAX_OUTPUT_PIXELS / (tw * th)) ** 0.5
    tw = max(1, int(tw * scale))
    th = max(1, int(th * scale))
    return tw, th


class CropStore:
    """数据集裁剪输出目录与每图裁剪记录.

    输出目录约定: 命名选区写入 ``root/{部位名}/{stem}.png``, 未命名选区写入
    ``root/crops/{stem}.png``; 每图各部位记录保存在 ``.crops/{stem}.json``.

    Attributes:
        _layout (DatasetLayout): 数据集存储布局.
        _records (CropRecordStore): 每图裁剪记录存储对象.

    Callers:
        - ``services/dataset/runtime.py:Dataset.__init__``
        - ``routes/crop.py`` / ``services/dataset/listing.py``
    """

    def __init__(self, layout: DatasetLayout) -> None:
        """绑定数据集存储布局.

        Args:
            layout (DatasetLayout): 数据集存储布局.

        Returns:
            None

        Callers:
            - ``services/dataset/runtime.py:Dataset.__init__``
        """
        self._layout = layout
        self._records: CropRecordStore = layout.crops

    @property
    def crops_dir(self) -> Path:
        """未命名选区输出目录.

        Returns:
            Path: ``root/crops``.
        """
        return self._layout.crops_dir

    def part_dir(self, name: str) -> Path:
        """部位输出目录: ``root/{name}/``.

        Args:
            name (str): 部位目录名.

        Returns:
            Path: 部位目录绝对路径.

        Callers:
            - ``routes/crop.py:_out_dir_for``
        """
        return self._layout.root / name

    def ensure_part_dir(self, name: str) -> Path:
        """确保部位输出目录存在并返回其路径.

        Args:
            name (str): 部位目录名.

        Returns:
            Path: 部位目录绝对路径.

        Callers:
            - ``routes/crop.py:_out_dir_for``
        """
        path = self.part_dir(name)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def has_output(self, stem: str, part_name: str | None = None) -> bool:
        """判断指定部位的裁剪输出是否存在.

        Args:
            stem (str): 源图文件名 stem.
            part_name (str | None): 部位名; 为空时检查 ``crops/``.

        Returns:
            bool: 输出文件存在时为 True.

        Callers:
            - ``routes/crop.py:get_crop_state``
        """
        return self.output_path(stem, part_name).is_file()

    def part_dirs(self) -> list[Path]:
        """列出已存在的部位输出目录.

        video 目录是切帧来源的工作目录而非部位输出目录, 不在列.

        Returns:
            list[Path]: 部位目录绝对路径列表(按名称自然序).

        Callers:
            - ``routes/crop.py:get_config`` / `get_crop_state`
            - ``services/dataset/listing.py:marked_stems``
        """
        out = []
        for path in sorted(self._layout.root.iterdir(), key=lambda p: natural_key(p.name)):
            if (
                path.is_dir()
                and path.name not in RESERVED_DIR_NAMES
                and path.name != VIDEO_DIRNAME
                and not path.name.startswith(".")
            ):
                out.append(path)
        return out

    def output_path(self, stem: str, part_name: str | None = None) -> Path:
        """计算裁剪输出文件路径.

        Args:
            stem (str): 源图文件名 stem.
            part_name (str | None): 部位名; 为空时写入 ``crops/``.

        Returns:
            Path: 输出 PNG 的绝对路径.

        Callers:
            - ``routes/crop.py:_resolve_out_path``
        """
        base = self.part_dir(part_name) if part_name else self.crops_dir
        return base / f"{stem}.png"

    def load(self, stem: str) -> CropImageState:
        """读取单张源图的裁剪输出记录.

        Args:
            stem (str): 源图文件名 stem.

        Returns:
            CropImageState: 部位输出记录; 无记录文件时返回空状态.

        Callers:
            - ``routes/crop.py:get_crop_state``
        """
        return self._records.load(stem)

    def record(self, stem: str, saved: list[CropSavedItem]) -> None:
        """把本轮保存的输出记录合并写入裁剪记录文件.

        Args:
            stem (str): 源图文件名 stem.
            saved (list[CropSavedItem]): 本轮保存的输出列表.

        Returns:
            None

        Callers:
            - ``routes/crop.py:save_crops``
        """
        self._records.record(stem, saved)
