"""图片目录列表: 筛选 / 裁剪 / 蒙版 / 描述四个视图共用同一套构建逻辑.

Callers:
    - ``routes/images.py:list_images``
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from services.analysis.scoring import load_item_scores, load_score_json
from services.core.thumbnailer import image_size
from services.dataset.captions import load_captions
from services.dataset.image_meta import image_scores, posted_at_index
from services.dataset.runtime import Dataset
from services.dataset.workdir import IMAGE_EXTS, WorkDir, WorkImage
from services.models import ImageListItem
from services.state.mask import has_mask

# 蒙板工作分辨率上限(px): 蒙版页按该长边钳制列表尺寸与画布尺寸.
PAINT_CANVAS_MAX = 2048

# 视图名; 各视图只计算自身需要的状态字段.
VIEWS = frozenset({'filter', 'crop', 'paint', 'caption'})


def canvas_size(path: Path) -> tuple[int, int]:
    """钳制到蒙板工作分辨率的图片尺寸.

    Args:
        path (Path): 图片绝对路径.

    Returns:
        tuple[int, int]: 长边不超过 ``PAINT_CANVAS_MAX`` 的 (宽, 高).

    Raises:
        OSError: 无法读取图片尺寸.

    Callers:
        - ``services/dataset/listing.py:build_item``
        - ``routes/alpha_paint.py:serve_original_image``
        - ``routes/alpha_paint.py:get_existing_mask``
    """
    width, height = image_size(path)
    longest = max(width, height)
    if longest <= PAINT_CANVAS_MAX:
        return width, height
    scale = PAINT_CANVAS_MAX / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def marked_stems(ds: Dataset, source_dir: str) -> set[str]:
    """收集已有裁剪输出的源图 stem 集合.

    判定与 ``/crop/state`` 一致: 遍历部位目录与 ``crops/``, 存在同名图片即视为
    已标注; 当前源目录不兼作输出目标, 跳过.

    Args:
        ds (Dataset): 当前数据集, 用于定位部位与 crops 目录.
        source_dir (str): 当前源目录名前缀; 为空时不做排除.

    Returns:
        set[str]: 已有裁剪输出的源图 stem.

    Callers:
        - ``services/dataset/listing.py:build_items``
    """
    stems: set[str] = set()
    for directory in [*ds.list_part_dirs(), ds.crops_dir]:
        if source_dir and directory.name.lower() == source_dir.lower():
            continue
        if not directory.is_dir():
            continue
        for file in directory.iterdir():
            if file.is_file() and file.suffix.lower() in IMAGE_EXTS:
                stems.add(file.stem)
    return stems


def build_item(
    ds: Dataset,
    img: WorkImage,
    view: str,
    *,
    selected: bool = False,
    trashed: bool = False,
    marked: bool = False,
    captions: list[str] | None = None,
    posted_at: str = '',
    aesthetic: float | None = None,
    scores: dict[str, float] | None = None,
) -> ImageListItem:
    """构建单张图片的列表项.

    Args:
        ds (Dataset): 当前数据集, 用于缩略图与蒙版目录.
        img (WorkImage): 图片及其工作目录.
        view (str): 视图名, 决定尺寸口径与蒙版状态.
        selected (bool): 是否已选中, 仅筛选视图使用.
        trashed (bool): 是否位于回收站, 仅筛选视图使用.
        marked (bool): 是否已有本页标注产物(裁剪输出或蒙版), 见 `view`.
        captions (list[str] | None): 现有描述, 仅描述视图使用.
        posted_at (str): 发布时间.
        aesthetic (float | None): 美学分.
        scores (dict[str, float] | None): 各评分项分值.

    Returns:
        ImageListItem: 列表项.

    Callers:
        - ``services/dataset/listing.py:build_items``
    """
    width, height = canvas_size(img.abs) if view == 'paint' else image_size(img.abs)
    return ImageListItem(
        path=img.rel,
        stem=img.stem,
        suffix=img.suffix,
        size=img.size,
        width=width,
        height=height,
        thumbnail_hash=ds.thumbnailer.hash_for(img.rel),
        dir=img.work.name,
        siblings=list(img.sibling_rels),
        selected=selected,
        trashed=trashed,
        marked=has_mask(ds.mask_dir, img.rel) if view == 'paint' else marked,
        captions=list(captions or []),
        posted_at=posted_at,
        aesthetic=aesthetic,
        scores=dict(scores or {}),
    )


def build_items(
    ds: Dataset,
    works: Sequence[WorkDir],
    view: str,
    *,
    show_trash: bool = False,
) -> list[ImageListItem]:
    """按视图构建所选工作目录的图片列表.

    Args:
        ds (Dataset): 当前数据集.
        works (Sequence[WorkDir]): 参与列表的工作目录.
        view (str): 视图名, 取值为 ``filter`` / ``crop`` / ``paint`` / ``caption``.
        show_trash (bool): 是否并入回收站条目, 仅筛选视图使用.

    Returns:
        list[ImageListItem]: 按工作目录与自然序排列的列表项.

    Raises:
        ValueError: 视图名未知.

    Callers:
        - ``routes/images.py:list_images``
    """
    if view not in VIEWS:
        raise ValueError(f'未知列表视图: {view}')

    state = ds.state_manager.get() if view == 'filter' else None
    selected = set(state.selected.keys()) if state else set()
    trashed_names = set(state.trashed.keys()) if state else set()
    aesthetic_scores = load_score_json(ds.storage.aesthetic_scores_file) if view != 'caption' else {}
    item_scores = load_item_scores(ds.storage) if view != 'caption' else {}

    result: list[ImageListItem] = []
    seen: set[str] = set()

    for work in works:
        prefix = work.name + '/'
        store = load_captions(ds.storage.captions_file(work.path)) if view == 'caption' else {}
        posted = posted_at_index(work) if view != 'caption' else {}
        marks = marked_stems(ds, work.prefix) if view == 'crop' else set()

        for img in work.images():
            rel = img.rel
            if view == 'filter' and rel in trashed_names:
                continue
            if rel in seen:
                continue
            seen.add(rel)
            result.append(
                build_item(
                    ds,
                    img,
                    view,
                    selected=rel in selected,
                    marked=img.stem in marks,
                    captions=store.get(img.abs.name),
                    posted_at=posted.get(img.stem, ''),
                    aesthetic=aesthetic_scores.get(rel),
                    scores=image_scores(item_scores, rel),
                )
            )

        if view != 'filter' or not show_trash:
            continue

        trash_work = work.trashed()
        if trash_work.path.is_dir():
            for img in trash_work.images():
                if img.rel in seen:
                    continue
                seen.add(img.rel)
                result.append(
                    build_item(
                        ds,
                        img,
                        view,
                        selected=img.rel in selected,
                        trashed=True,
                        posted_at=posted.get(img.stem, ''),
                        aesthetic=aesthetic_scores.get(img.rel),
                        scores=image_scores(item_scores, img.rel),
                    )
                )
        else:
            for rel in trashed_names:
                if not rel.startswith(prefix) or rel in seen:
                    continue
                path = ds.trash_dir / rel
                if not path.is_file():
                    continue
                seen.add(rel)
                result.append(
                    _build_trashed(ds, path, rel, selected, posted, aesthetic_scores, item_scores)
                )

    return result


def _build_trashed(
    ds: Dataset,
    path: Path,
    rel: str,
    selected: set[str],
    posted: dict[str, str],
    aesthetic_scores: dict[str, float],
    item_scores: dict[str, dict[str, float]],
) -> ImageListItem:
    """构建仅存在于回收站目录中的列表项.

    Args:
        ds (Dataset): 当前数据集.
        path (Path): 回收站中的图片绝对路径.
        rel (str): 数据集根相对路径.
        selected (set[str]): 已选中的相对路径集合.
        posted (dict[str, str]): stem -> 发布时间.
        aesthetic_scores (dict[str, float]): 相对路径 -> 美学分.
        item_scores (dict[str, dict[str, float]]): 评分项 -> 相对路径 -> 分数.

    Returns:
        ImageListItem: 列表项.

    Callers:
        - ``services/dataset/listing.py:build_items``
    """
    width, height = image_size(path)
    return ImageListItem(
        path=rel,
        stem=Path(rel).stem,
        suffix=Path(rel).suffix.lower(),
        size=path.stat().st_size,
        width=width,
        height=height,
        thumbnail_hash=ds.thumbnailer.hash_for(rel),
        dir=rel.split('/', 1)[0],
        selected=rel in selected,
        trashed=True,
        posted_at=posted.get(Path(rel).stem, ''),
        aesthetic=aesthetic_scores.get(rel),
        scores=image_scores(item_scores, rel),
    )
