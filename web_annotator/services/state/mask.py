"""蒙板文件存储: alpha mask PNG 的路径、读取与保存.

蒙板存于独立的 mask 目录, 路径与原图相对数据集根的路径对应, 后缀 ``.png``:
``main/foo.png`` → ``mask/main/foo.png``, 部位图 ``head/foo.png`` →
``mask/head/foo.png``. 业务通过 ``Dataset.masks`` 获取 ``MaskStore`` 对象.

Callers:
    - ``services/dataset/runtime.py:Dataset.masks``
    - ``routes/alpha_paint.py`` / ``routes/birefnet.py`` /
      ``services/dataset/listing.py`` / ``services/ready.py``
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image

from services.core.atomic import atomic_save_image
from services.dataset.workdir import resolve_under

if TYPE_CHECKING:
    from services.dataset.workdir import WorkDir


class MaskStore:
    """数据集蒙板目录的封装对象.

    Attributes:
        _root (Path): 蒙板根目录.

    Callers:
        - ``services/dataset/runtime.py:Dataset.__init__``
        - ``routes/alpha_paint.py`` / ``routes/birefnet.py`` /
          ``services/dataset/listing.py`` / ``services/ready.py``
    """

    def __init__(self, root: Path) -> None:
        """绑定蒙板根目录.

        Args:
            root (Path): 蒙板根目录.

        Returns:
            None

        Callers:
            - ``services/dataset/runtime.py:Dataset.__init__``
        """
        self._root = root

    def path(self, src_rel: str) -> Path:
        """计算原图对应的蒙板文件路径.

        Args:
            src_rel (str): 相对数据集根的图片路径(含子目录名, 如 ``main/foo.png``).

        Returns:
            Path: 位于蒙板根目录下的绝对路径.

        Raises:
            ValueError: 路径越界.

        Callers:
            - ``services/state/mask.py:MaskStore.has`` / `load` / `save`
            - ``routes/alpha_paint.py:get_existing_mask`` / `serve_mask_preview`
        """
        return resolve_under(self._root, str(Path(src_rel).with_suffix(".png")))

    def has(self, src_rel: str) -> bool:
        """判断对应蒙板文件是否存在.

        Args:
            src_rel (str): 相对数据集根的图片路径.

        Returns:
            bool: 蒙板文件存在时为 True.

        Callers:
            - ``services/dataset/listing.py:build_item``
            - ``services/ready.py:subdir_mask_stats``
            - ``services/analysis/birefnet.py:run_birefnet_mask``
            - ``services/analysis/sam3.py:run_sam3_expression_mask``
        """
        return self.path(src_rel).is_file()

    def load(self, src_rel: str, size: tuple[int, int]) -> np.ndarray | None:
        """加载已保存的 alpha 蒙板.

        Args:
            src_rel (str): 相对数据集根的图片路径.
            size (tuple[int, int]): 期望 ``(width, height)``; 不一致时返回 None.

        Returns:
            np.ndarray | None: ``uint8`` 单通道数组; 文件不存在或尺寸不符时为 None.

        Raises:
            OSError: 无法读取文件.
            UnidentifiedImageError: 文件不是可识别图像.

        Callers:
            - ``routes/alpha_paint.py:get_existing_mask`` / `serve_mask_preview`
            - ``services/analysis/sam3.py:run_sam3_expression_mask``
        """
        path = self.path(src_rel)
        if not path.is_file():
            return None
        with Image.open(path) as image:
            if image.size != size:
                return None
            # mask 恒以单通道 L 存储, 直接取 "L" 通道(L/LA 均可), 无需在线转换其他颜色模式.
            return np.array(image.getchannel("L"), dtype=np.uint8, copy=True)

    def save(self, src_rel: str, alpha: np.ndarray) -> Path:
        """保存蒙板为灰度 PNG(单通道 L, 像素值即 0-255 蒙板, 无损).

        Args:
            src_rel (str): 相对数据集根的图片路径.
            alpha (np.ndarray): 单通道 ``uint8`` 数组.

        Returns:
            Path: 写入的绝对路径.

        Callers:
            - ``routes/alpha_paint.py:upload_mask``
            - ``services/analysis/birefnet.py:run_birefnet_mask``
            - ``services/analysis/sam3.py:run_sam3_expression_mask``
        """
        dest = self.path(src_rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        atomic_save_image(Image.fromarray(alpha, mode="L"), dest, "PNG")
        return dest

    def work_dir(self, work: "WorkDir") -> Path:
        """返回工作目录对应的蒙板子目录路径.

        Args:
            work (WorkDir): 工作目录对象.

        Returns:
            Path: ``mask/<工作目录名>``; 数据集根工作目录返回 ``mask`` 本身.

        Callers:
            - ``services/ready.py:_build_plan``
        """
        return self._root if work.name == "." else self._root / work.name
