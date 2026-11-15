"""
图片 API —— 列表 / 原图 / 色调相似. 缩略图通过 /thumb/ 静态目录直接提供. 
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from services.analysis.similarity import ColorIndex, fingerprint_file
from services.dataset.listing import VIEWS, build_items
from services.dataset.runtime import Dataset
from services.dataset.workdir import resolve_under
from services.models import (
    DirsResponse,
    ImageListItem,
    SimilarItem,
    SimilarResponse,
)

from routes.deps import DatasetDep, parse_dir_names, resolve_path

router = APIRouter(tags=["images"])


def _color_index(ds: Dataset) -> ColorIndex:
    """取数据集的颜色索引, 首次调用时创建.

    Args:
        ds (Dataset): 当前数据集.

    Returns:
        ColorIndex: 数据集级颜色索引.

    Callers:
        - ``routes/images.py:similar_images``
    """
    if ds.color_index is None:
        ds.color_index = ColorIndex()
    return ds.color_index


def _resolve_image(ds: Dataset, rel: str) -> Path:
    """在数据集根或回收站中解析图片路径.

    Args:
        ds (Dataset): 当前数据集.
        rel (str): 数据集根相对路径.

    Returns:
        Path: 图片绝对路径.

    Raises:
        HTTPException: 两处均不存在时返回 404.

    Callers:
        - ``routes/images.py:get_image``
        - ``routes/images.py:similar_images``
    """
    main = resolve_path(ds, rel)
    if main.is_file():
        return main
    trash = resolve_under(ds.trash_dir, rel)
    if trash.is_file():
        return trash
    raise HTTPException(404, "文件不存在")


@router.get("/dirs")
def list_dirs(ds: DatasetDep) -> DirsResponse:
    """列出工作子目录. 引用: 筛选页 DirPicker. """
    return DirsResponse(dirs=[w.to_info() for w in ds.work_dirs()], default="main")


@router.get("/images")
def list_images(
    ds: DatasetDep,
    view: str = Query("filter"),
    show_trash: bool = Query(False),
    dirs: str = Query(""),
    dir: str = Query("main"),
) -> list[ImageListItem]:
    """列出工作目录图片, 筛选 / 裁剪 / 蒙版 / 描述四个视图共用.

    Args:
        ds (Dataset): 当前数据集, 由依赖注入提供.
        view (str): 视图名 ``filter`` / ``crop`` / ``paint`` / ``caption``.
        show_trash (bool): 是否并入回收站条目, 仅筛选视图使用.
        dirs (str): 逗号分隔的工作目录名; 为空时回退 ``dir``.
        dir (str): 单个工作目录名.

    Returns:
        list[ImageListItem]: 列表项, 字段按视图填充.

    Raises:
        HTTPException: 视图名未知时返回 400.

    Callers:
        - ``frontend/src/lib/api.ts:listImages``
    """
    if view not in VIEWS:
        raise HTTPException(400, f"未知列表视图: {view}")
    works = ds.select_or_main(parse_dir_names(dirs, dir))
    return build_items(ds, works, view, show_trash=show_trash)


@router.get("/image")
def get_image(ds: DatasetDep, path: str = Query(...)) -> FileResponse:
    """返回原图文件(预览用). """
    file_path = _resolve_image(ds, path)
    return FileResponse(file_path)


@router.get("/images/similar")
async def similar_images(
    ds: DatasetDep,
    path: str = Query(...),
    limit: int = Query(8, ge=1, le=24),
) -> SimilarResponse:
    """按色调相似度返回若干张图(不含自身, 候选为同目录未删图). """
    rel = path.replace("\\", "/").lstrip("/")
    query_file = _resolve_image(ds, rel)

    work = ds.work_of(rel)

    state = ds.state_manager.get()
    selected = set(state.selected.keys())
    trashed_state = set(state.trashed.keys())
    candidates = [img.rel for img in work.images() if img.rel not in trashed_state]

    idx = _color_index(ds)
    idx.set_cache_dir(ds.thumbnailer.thumb_dir)

    thumb_map = {c: ds.thumbnailer.get_path(c) for c in candidates}
    idx.ensure_many(ds.root, candidates, thumb_map)

    q_thumb = ds.thumbnailer.get_path(rel) if (ds.root / rel).is_file() else None
    if q_thumb is not None and q_thumb.is_file():
        q = fingerprint_file(q_thumb)
    else:
        q = fingerprint_file(query_file)
    if q is None:
        return SimilarResponse(path=rel, similar=[])

    main_q = ds.root / rel
    if main_q.is_file():
        idx.put(rel, main_q.stat().st_mtime, q)

    hits = idx.similar_matrix(q, candidates, exclude=rel, limit=limit)

    out: list[SimilarItem] = []
    for sim_rel, dist in hits:
        await ds.thumbnailer.ensure_async(sim_rel)
        w, h = image_size(ds.root / sim_rel)
        out.append(
            SimilarItem(
                path=sim_rel,
                stem=Path(sim_rel).stem,
                width=w,
                height=h,
                selected=sim_rel in selected,
                trashed=sim_rel in trashed_state,
                thumbnail_hash=ds.thumbnailer.hash_for(sim_rel),
                distance=round(dist, 6),
            )
        )
    return SimilarResponse(path=rel, similar=out)
