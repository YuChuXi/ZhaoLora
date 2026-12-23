"""在线来源 API: 搜索 / 预览代理 / 下载到工作目录. """

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from routes.deps import DatasetDep, jobs
from services.core.jobs import EmitFn, JobProgress
from services.core.natural import natural_key
from services.dataset.runtime import Dataset
from services.dataset.workdir import IMAGE_EXTS
from services.models import (
    BatchParamsBody,
    BatchStartBody,
    BooruDownloadResult,
    BooruPost,
    BooruSearchResult,
    BooruSourcesResponse,
    BooruUndownloadResult,
    ConditionField,
    ConditionOption,
    JobSubmitResponse,
    SourceCondition,
)
from services.online_sources import (
    download_post,
    get_source,
    is_downloaded,
    list_source_names,
    local_rel_path,
    remove_download,
)
from services.online_sources import (
    regenerate_captions as _regenerate_captions,
)
from services.online_sources.batch import (
    BatchRun,
    get_progress,
    register_progress,
    run_batch,
)
from services.core.http import NetworkError as _NetworkError
from services.core.http import run_isolated
from services.online_sources.framework.base import SOURCES, detect_source
from services.online_sources.framework.thumb_cache import ThumbCache

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/online-sources", tags=["online-sources"])

_NETWORK_ERRORS = (RuntimeError, OSError, _NetworkError)


class SearchBody(BaseModel):
    """Booru 搜索请求体."""

    source: str = Field(..., description="来源名, 如 gelbooru | danbooru | e621")
    tags: str = ""
    page: int = Field(1, ge=1, le=10000)
    session: str = Field("", description="会话式来源的续拉 token; 新搜索留空")
    order: str = Field("", description="空 | score | id | id_asc")
    extra: str = Field("", description="额外元标签, 如 rating:g width:>=1920")
    dir: str = Field("main", description="用于标记已下载的工作子目录")


class DownloadBody(BaseModel):
    """Booru 下载 / 取消下载请求体."""

    source: str
    id: str = Field(..., min_length=1)
    filename: str = ""
    dir: str = Field("main", description="数据集根下的工作子目录")
    overwrite: bool = False
    post: dict | None = Field(None, description="前端搜索阶段持有的帖子, 供下载直接取用")


@router.get("/sources")
def list_sources() -> BooruSourcesResponse:
    """列出可用图站与代理。

    Returns:
        BooruSourcesResponse: 含来源名列表与代理地址。
    """
    proxy = os.environ.get("HTTP_PROXY", "") or os.environ.get("HTTPS_PROXY", "")
    names = list_source_names()
    conditions = {
        name: SourceCondition(
            fields=[
                ConditionField(
                    kind=field.kind,
                    key=field.key,
                    label=field.label,
                    options=[
                        ConditionOption(value=option.value, label=option.label)
                        for option in field.options
                    ],
                    join=field.join,
                    date=field.date,
                    raw=field.raw,
                    placeholder=field.placeholder,
                    lo_token=field.lo_token,
                    hi_token=field.hi_token,
                )
                for field in spec.fields
            ],
            default=spec.default,
        )
        for name in names
        if (spec := SOURCES[name].condition) is not None
    }
    return BooruSourcesResponse(
        sources=names,
        conditions=conditions,
        proxy=proxy.strip(),
    )


@router.get("/tag-suggest")
async def tag_suggest(
    source: str = Query(..., description="支持标签补全的来源, 如 gelbooru | danbooru | e621"),
    q: str = Query(..., min_length=1, max_length=100, description="标签前缀"),
    limit: int = Query(10, ge=1, le=50),
) -> dict:
    """标签自动补全。

    Args:
        source (str): 来源名(支持标签补全的来源)。
        q (str): 标签前缀, 长度 1-100。
        limit (int): 返回数量上限, 1-50。

    Returns:
        dict: ``{"tags": [{"name": str, "note": str, "count": int}]}``; ``note`` 为
        来源声明的分类显示名, 未登记的分类留空.

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    try:
        src = get_source(source)
    except ValueError:
        raise HTTPException(404, f"未知来源: {source}") from None
    try:
        tags = await src.autocomplete(q, limit)
    except _NETWORK_ERRORS as e:
        logger.warning("标签补全上游异常: %s: %s", type(e).__name__, e)
        raise HTTPException(502, f"补全失败: {e}") from e
    return {
        "tags": [
            {
                "name": item["name"],
                "note": src.tag_categories.get(item["category"], ""),
                "count": item["count"],
            }
            for item in tags
            if item.get("name")
        ]
    }


@router.post("/search")
async def search(ds: DatasetDep, body: SearchBody) -> BooruSearchResult:
    """搜索图站并标记本地下载状态。

    Args:
        ds (Dataset): 当前数据集, 由依赖注入提供。
        body (SearchBody): 搜索参数, 含来源、标签、分页、排序等。

    Returns:
        BooruSearchResult: 搜索结果, 含帖子列表与本地下载状态。

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    source = body.source.strip().lower()
    src = get_source(source)
    order = (body.order or "").strip().lower()
    if order and src.valid_orders and order not in src.valid_orders:
        raise HTTPException(400, f"不支持的排序: {body.order}")
    query = src.build_search_query(body.tags, order=order, extra=body.extra or "")
    try:
        out_dir = ds.work_dir(body.dir).path
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    try:
        if src.session_based:
            raw_posts, has_more, session = await src.search_session(
                body.tags, body.session or "", order, extra=body.extra or "",
            )
        else:
            raw_posts, has_more = await src.search(
                body.tags, body.page, order, extra=body.extra or "",
            )
            session = ""
        for post in raw_posts:
            post.stem = src.file_stem(post.id)
            post.filename = f"{post.stem}.png"
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except _NETWORK_ERRORS as e:
        logger.warning("搜索上游异常: %s: %s", type(e).__name__, e)
        raise HTTPException(502, f"搜索失败: {e}") from e

    posts: list[BooruPost] = []
    for post in raw_posts:
        if post.is_video:
            # 视频帖产物在数据集根 video 目录, 以 BV 前缀判定 (BBDown 命名 {bvid}_{标题}...)
            video_dir = ds.video_dir
            post.downloaded = video_dir.is_dir() and any(video_dir.glob(f"{post.id}_*"))
        else:
            post.downloaded = is_downloaded(out_dir, post.filename)
        posts.append(post)

    logger.info(
        "数据集 %s 发起搜索: 来源=%s 标签=%r 第%d页 命中%d条",
        ds.name, source, body.tags.strip(), body.page, len(posts),
    )
    return BooruSearchResult(
        source=source,
        tags=body.tags.strip(),
        extra=(body.extra or "").strip(),
        order=order,
        query=query,
        dir=body.dir,
        page=body.page,
        count=len(posts),
        has_more=has_more,
        session=session,
        stored=sum(1 for p in out_dir.iterdir() if p.suffix.lower() in IMAGE_EXTS),
        posts=posts,
    )


@router.get("/{source}-image", response_model=None)
async def proxy_image(
    request: Request,
    source: str,
    url: str = Query(..., min_length=8, description="图床原图 URL"),
    id: str = Query(None, description="Gelbooru 帖 id, 用于合法性校验"),
    kind: str = Query("", description="thumb 或 sample"),
) -> Response:
    """按来源代理图片(防盗链); 缩略图经缓存库, 其余类型流式传输.

    图床白名单 / 防盗链头 / 超时均由各 ``SourceClient`` 自描述, 见
    ``SourceClient.proxy_image``。``kind=thumb`` 且缓存启用时, 先查缓存库,
    命中直接以字节响应, 未命中拉取后写入缓存再响应; ``sample`` 等大图不缓存。

    Args:
        request (Request): 请求对象, 用于取缓存管理器。
        source (str): 来源名。
        url (str): 图床原图 URL, 长度至少 8。
        id (str | None): Gelbooru 帖 id, 用于合法性校验。
        kind (str): 缩略图(thumb)或样本图(sample)。

    Returns:
        Response: 缓存命中或未命中时的字节响应, 或大图的流式响应; 均含缓存头。

    Callers:
        - ``frontend/src/lib/api.ts:thumbUrl`` / `sampleUrl`
    """
    try:
        src = get_source(source)
    except ValueError:
        raise HTTPException(404, f"未知来源: {source}") from None
    pid = (id or "").strip()
    if pid and ("/" in pid or "\\" in pid or ".." in pid):
        raise HTTPException(400, "非法 id")

    cache: ThumbCache = request.app.state.online_thumb_cache
    headers = {"Cache-Control": "public, max-age=86400"}
    try:
        if kind == "thumb" and cache.enabled:
            data, ctype, hit = await cache.fetch(
                url, lambda: src.proxy_image(url, kind=kind)
            )
            headers["X-Thumb-Cache"] = "hit" if hit else "miss"
            return Response(content=data, media_type=ctype, headers=headers)
        ctype, chunks = await src.proxy_image(url, kind=kind)
        headers["X-Thumb-Cache"] = "off"
        return StreamingResponse(chunks, media_type=ctype, headers=headers)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except _NetworkError as e:
        logger.warning("图片代理上游异常: %s: %s", type(e).__name__, e)
        raise HTTPException(502, f"图片拉取失败: {e}") from e


async def _cancel_on_disconnect(request: Request, task: asyncio.Task) -> None:
    """客户端断开时取消正在执行的下载任务。

    下载网络 IO 全部位于 await 点, task.cancel() 会在此抛 CancelledError;
    同步写文件块要么完整执行要么未执行, 不会留下半截目标文件。

    Args:
        request (Request): 请求对象, 用于探测连接是否已断开。
        task (asyncio.Task): 封装的下载协程。

    Returns:
        None: 无返回值, 仅在断连时取消任务。

    Callers:
        - ``routes/online_sources.py:download``
    """
    while not task.done():
        if await request.is_disconnected():
            task.cancel()
            return
        await asyncio.sleep(0.2)


@router.post("/download")
async def download(
    request: Request, ds: DatasetDep, body: DownloadBody
) -> BooruDownloadResult | JobSubmitResponse:
    """下载帖子: 图片帖同步, 视频帖提交长任务。

    图片帖同步下载到 ``body.dir`` 子目录; 视频帖 (``post.is_video``) 提交为
    长任务异步下载到数据集 ``video`` 目录, 返回 ``JobSubmitResponse`` 供前端
    监听进度。

    Args:
        request (Request): FastAPI 请求对象, 由路由参数注入。
        ds (Dataset): 当前数据集, 由依赖注入提供。
        body (DownloadBody): 下载参数, 含来源、帖子 id、目录、是否覆盖、帖子原始数据。

    Returns:
        BooruDownloadResult | JobSubmitResponse: 图片帖返回下载结果; 视频帖返回任务提交响应。

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    source = body.source.strip().lower()
    try:
        get_source(source)
    except ValueError:
        raise HTTPException(400, f"不支持的源: {body.source}")
    root = ds.root
    if not body.post:
        raise HTTPException(400, "缺少帖子数据 post")
    post = BooruPost.model_validate(body.post)

    if post.is_video:
        logger.info("数据集 %s 提交视频下载: 帖子id=%s", ds.name, post.id)
        return await _submit_video_download(request, ds, source, post)

    try:
        work = ds.work_dir(body.dir)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    task = asyncio.create_task(
        download_post(
            source,
            post,
            work.path,
            overwrite=body.overwrite,
        )
    )
    await _cancel_on_disconnect(request, task)
    try:
        result = task.result()
    except asyncio.CancelledError:
        raise HTTPException(499, "客户端已断开，下载已取消")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except RuntimeError as e:
        msg = str(e)
        code = 429 if "429" in msg else 502
        raise HTTPException(code, f"下载失败: {e}") from e
    except (OSError, _NetworkError) as e:
        logger.warning("下载上游异常: %s: %s", type(e).__name__, e)
        raise HTTPException(502, f"下载失败: {e}") from e
    rel = local_rel_path(root, result.path)
    thumb = ds.thumbnailer
    await thumb.refresh_async(rel)
    logger.info("数据集 %s 下载完成: 帖子id=%s -> %s", ds.name, result.id, rel)
    return result.model_copy(
        update={
            "dir": work.name,
            "filename": Path(result.path).name,
            "rel_path": rel,
            "thumbnail_hash": thumb.hash_for(rel),
            "path": rel,
            "tags_path": local_rel_path(root, Path(result.tags_path)),
        }
    )


async def _submit_video_download(
    request: Request, ds: Dataset, source: str, post: BooruPost
) -> JobSubmitResponse:
    """提交视频下载长任务, 经 ``download_post`` 写入数据集 ``video`` 目录。

    工作线程内运行 ``download_post`` (视频帖进入对应来源的 ``download`` 视频
    分支, B 站用 BBDown, 其余来源下载原始文件); 异常由 ``JobManager`` 捕获并
    置为 error 状态, 本函数无需自行捕获处理异常。任务在 ``network`` 互斥组内
    排队依次执行 (BBDown 单任务已占满下载带宽, 多任务串行), 与批量下载同组
    互斥; 同一视频重复提交排队后命中产物已存在的跳过语义。

    Args:
        request (Request): 请求对象。
        ds (Dataset): 当前数据集。
        source (str): 来源名。
        post (BooruPost): 视频帖 (``is_video`` 为真)。

    Returns:
        JobSubmitResponse: 任务提交结果, 前端据 ``job_id`` 监听进度。

    Callers:
        - ``routes/online_sources.py:download``
    """
    mgr = jobs(request)
    video_dir = ds.video_dir

    def run(emit: EmitFn) -> None:
        """工作线程入口。

        Args:
            emit (EmitFn): 任务事件推送回调。

        Returns:
            None: 无返回值, 仅推送进度并完成下载。

        Callers:
            - ``services/core/jobs.py:JobManager.submit``
        """
        prog = JobProgress(
            status="running", phase="downloading", total=1, message="正在下载视频"
        )
        emit(prog.snapshot())

        def on_progress(pct: int, total: int) -> None:
            """把来源的百分比进度写入快照并推送。

            Args:
                pct (int): 进度百分比。
                total (int): 总量。

            Returns:
                None: 无返回值, 仅推送快照。

            Callers:
                - ``services/online_sources/framework/media.py:download_post`` (经 ``emit`` 回调)
            """
            prog.done = pct
            prog.total = total
            prog.message = f"正在下载视频 {pct}%"
            emit(prog.snapshot())

        result = asyncio.run(
            run_isolated(download_post(source, post, video_dir, overwrite=False, emit=on_progress))
        )
        if len(result.files) > 1:
            done_msg = f"视频下载完成: {len(result.files)} 个分P"
        else:
            done_msg = f"视频下载完成: {Path(result.path).name}"
        prog.status = prog.phase = "done"
        prog.done = prog.total = 1
        prog.message = done_msg
        emit(prog.snapshot())

    job_id = await mgr.submit(
        kind="video_download",
        group="network",
        dataset=ds.name,
        run=run,
    )
    return JobSubmitResponse(ok=True, job_id=job_id)


@router.post("/undownload")
def undownload(ds: DatasetDep, body: DownloadBody) -> BooruUndownloadResult:
    """删除工作目录中该帖已下载文件。

    Args:
        ds (Dataset): 当前数据集, 由依赖注入提供。
        body (DownloadBody): 取消下载参数, 含来源、文件名、目录。

    Returns:
        BooruUndownloadResult: 含删除的图片列表与目录名。

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    source = body.source.strip().lower()
    try:
        get_source(source)
    except ValueError:
        raise HTTPException(400, f"不支持的源: {body.source}")
    try:
        work = ds.work_dir(body.dir)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    try:
        result = remove_download(source, body.filename.strip(), work.path)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    # 用 remove_download 返回的真实文件名清理缩略图缓存
    thumb = ds.thumbnailer
    for img in result.images:
        path = thumb.get_path(f"{work.name}/{img}")
        if path.is_file():
            path.unlink()

    logger.info(
        "数据集 %s 取消下载: 帖子文件名=%s 移除%d个文件",
        ds.name, body.filename.strip(), len(result.images),
    )
    return result.model_copy(update={"dir": work.name})


@router.post("/batch/start")
async def batch_start(
    request: Request, ds: DatasetDep, body: BatchStartBody
) -> JobSubmitResponse:
    """提交批量下载长任务。

    进度见 GET /api/jobs/{id}/events；刷新后用 GET /api/jobs/active?kind=online_batch&dataset={dataset} 重连。

    Args:
        request (Request): FastAPI 请求对象, 由路由参数注入。
        ds (Dataset): 当前数据集, 由依赖注入提供。
        body (BatchStartBody): 批量下载参数, 含来源、标签、分页、连接、限速等。

    Returns:
        JobSubmitResponse: 含 job_id, 前端据以订阅 SSE 进度。

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    source = body.source.strip().lower()
    src = get_source(source)
    order = (body.order or "").strip().lower()
    if order and src.valid_orders and order not in src.valid_orders:
        raise HTTPException(400, f"不支持的排序: {body.order}")

    mgr = jobs(request)
    existing = mgr.find_active(dataset=ds.name, kind="online_batch")
    if existing is not None:
        raise HTTPException(409, "批量下载已在进行中")

    try:
        out_dir = ds.work_dir(body.dir).path
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    prog = BatchRun(
        conn=body.conn,
        rate_rps=body.rate_rps,
        total=body.limit,
    )
    thumb = ds.thumbnailer
    tags = body.tags
    extra = body.extra or ""
    start_page = body.page
    root = ds.root
    anima_format = bool(body.anima_format)
    include_meta_tags = bool(body.include_meta_tags)
    keep_underscores = bool(body.keep_underscores)
    job_box: dict[str, str] = {"id": ""}

    def run(emit: EmitFn) -> None:
        """工作线程入口。

        Args:
            emit (EmitFn): 任务事件推送回调。

        Returns:
            None: 无返回值, 由 ``run_batch`` 内部推送进度。

        Callers:
            - ``services/core/jobs.py:JobManager.submit``
        """
        run_batch(
            job_id=job_box["id"],
            source=source,
            tags=tags,
            extra=extra,
            order=order,
            out_dir=out_dir,
            video_dir=ds.video_dir,
            root=root,
            start_page=start_page,
            progress=prog,
            emit=emit,
            thumbnailer=thumb,
            anima_format=anima_format,
            include_meta_tags=include_meta_tags,
            keep_underscores=keep_underscores,
        )

    job_id = await mgr.submit(
        kind="online_batch",
        group="network",
        dataset=ds.name,
        run=run,
        cancel_fn=lambda: setattr(prog, "cancel_requested", True),
    )
    job_box["id"] = job_id
    register_progress(job_id, prog)
    logger.info(
        "数据集 %s 启动批量下载: job=%s 来源=%s 标签=%r 目标%d个",
        ds.name, job_id, source, body.tags, body.limit,
    )
    return JobSubmitResponse(ok=True, job_id=job_id)


@router.post("/batch/params")
def batch_params(request: Request, ds: DatasetDep, body: BatchParamsBody) -> JobSubmitResponse:
    """运行中更新数量 / 连接 / 限速。

    Args:
        request (Request): FastAPI 请求对象, 由路由参数注入。
        ds (Dataset): 当前数据集, 由依赖注入提供。
        body (BatchParamsBody): 参数更新体, 含 limit/conn/rate_rps 可选字段。

    Returns:
        JobSubmitResponse: 含原 job_id, 便于前端续接进度。

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    job = jobs(request).find_active(dataset=ds.name, kind="online_batch")
    if job is None:
        raise HTTPException(404, "没有进行中的批量任务")
    prog = get_progress(job.id)
    if prog is None:
        raise HTTPException(404, "没有进行中的批量任务")
    if body.limit is not None:
        prog.total = body.limit
    if body.conn is not None:
        prog.conn = body.conn
    if body.rate_rps is not None:
        prog.rate_rps = body.rate_rps
    logger.info(
        "数据集 %s 更新批量参数: job=%s limit=%s conn=%s rate_rps=%s",
        ds.name, job.id, prog.total, prog.conn, prog.rate_rps,
    )
    return JobSubmitResponse(ok=True, job_id=job.id)


class RegenerateCaptionsBody(BaseModel):
    """批量重生成 caption 请求."""

    dir: str = Field("main", description="工作子目录")
    anima_format: bool = Field(True, description="Anima 格式")
    include_meta_tags: bool = Field(False, description="包含元数据标签")
    keep_underscores: bool = Field(False, description="保留下划线")


@router.post("/regenerate-captions")
async def regenerate_captions(ds: DatasetDep, body: RegenerateCaptionsBody) -> dict:
    """从各来源 meta 目录批量重生成旁路 .txt。

    Args:
        ds (Dataset): 当前数据集, 由依赖注入提供。
        body (RegenerateCaptionsBody): 重生成参数, 含目录、格式、元数据开关。

    Returns:
        dict: ``{"ok": bool, "count": int}``, 含成功标志与重生成数量。

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    try:
        out_dir = ds.work_dir(body.dir).path
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    count = await _regenerate_captions(
        out_dir,
        anima_format=body.anima_format,
        include_meta_tags=body.include_meta_tags,
        keep_underscores=body.keep_underscores,
    )
    logger.info("数据集 %s 重生成 caption: 共%d对", ds.name, count)
    return {"ok": True, "count": count}


class RefreshMetadataBody(BaseModel):
    """刷新元数据请求."""

    dir: str = Field("main", description="工作子目录")


@router.post("/refresh-metadata")
async def refresh_metadata(
    request: Request, ds: DatasetDep, body: RefreshMetadataBody
) -> JobSubmitResponse:
    """扫描现有图片, 根据文件名 ID 重新拉取 booru 元数据(长任务)。

    Args:
        request (Request): FastAPI 请求对象, 由路由参数注入。
        ds (Dataset): 当前数据集, 由依赖注入提供。
        body (RefreshMetadataBody): 刷新参数, 含工作子目录。

    Returns:
        JobSubmitResponse: 含 job_id, 前端据以订阅 SSE 进度。

    Callers:
        - ``frontend/src/filter/useFilterPage.ts``
    """
    try:
        ds.work_dir(body.dir)  # 仅校验目录合法
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    def run(emit: EmitFn) -> None:
        """工作线程: 扫描目录并按文件名 ID 重新拉取元数据.

        Args:
            emit (EmitFn): 任务事件推送回调.

        Returns:
            None: 无返回值, 进度经 ``emit`` 推送.

        Callers:
            - ``services/core/jobs.py:JobManager.submit``
        """
        asyncio.run(
            run_isolated(
                _run_refresh(
                    ds.work_dir(body.dir).path if body.dir else ds.root,
                    emit,
                )
            )
        )

    async def _run_refresh(scan_dir: Path, emit: EmitFn) -> None:
        """逐个文件按来源前缀重新拉取在线来源元数据.

        Args:
            scan_dir (Path): 待扫描目录.
            emit (EmitFn): 任务事件推送回调.

        Returns:
            None: 无返回值, 进度经 ``emit`` 推送.

        Callers:
            - ``routes/online_sources.py:refresh_metadata`` (经 ``asyncio.run``)
        """
        scan_dir = scan_dir.resolve()
        files: list[tuple[str, str]] = []  # (source, pid)
        for f in sorted(scan_dir.iterdir(), key=lambda p: natural_key(p.name)):
            if not f.is_file() or f.suffix.lower() not in IMAGE_EXTS:
                continue
            detected = detect_source(f.stem)
            if detected:
                files.append((*detected,))

        total = len(files)
        prog = JobProgress(status="running", phase="running", total=total)
        if not total:
            prog.status = prog.phase = "done"
            prog.message = "未识别到在线来源文件(文件名无来源前缀)"
            emit(prog.snapshot())
            return

        stats: dict[str, int] = {}
        errors: list[str] = []
        prog.message = f"共 {total} 个文件"
        emit(prog.snapshot())

        for i, (source, pid) in enumerate(files):
            prog.done = i + 1
            prog.current = f"{source}:{pid}"
            prog.message = f"[{i + 1}/{total}] {source}:{pid}"
            emit(prog.snapshot())
            try:
                src = get_source(source)
                await src.fetch_meta(scan_dir, pid)
                stats[source] = stats.get(source, 0) + 1
                prog.ok += 1
            except Exception as e:
                errors.append(f"{source}:{pid} {e}")
                prog.failed += 1
                prog.log(f"元数据刷新失败: {source}:{pid} — {e}")

        parts = [f"{s}: {c}" for s, c in sorted(stats.items())]
        parts.append(f"错误 {len(errors)}")
        prog.status = prog.phase = "done"
        prog.current = ""
        prog.message = ", ".join(parts)
        emit(prog.snapshot())

    job_id = await jobs(request).submit(kind="refresh_meta", group="compute", dataset=ds.name, run=run)
    logger.info("数据集 %s 刷新元数据: job=%s 目录=%s", ds.name, job_id, body.dir)
    return JobSubmitResponse(ok=True, job_id=job_id)
