#!/usr/bin/env python3
"""
网页图片标注工具. 

配置经 ``web_annotator/.env`` 与 ``ANNOTATOR_*`` 环境变量提供, 应用初始化在 FastAPI
``lifespan`` 中完成; 任务根由 ``ANNOTATOR_DATA_DIR`` 指定(如 datasets/), 任务须在界面
手动加入清单 (datasets/.annotator_tasks.json), 不会因磁盘子目录自动出现. 

用法 (从仓库根目录启动):
  .venv/bin/uvicorn server:app --app-dir web_annotator --host 0.0.0.0 --port 8765
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import Message

# 启动前加载 web_annotator/.env (与当前工作目录无关), 供数据源凭据、模型路径与
# 服务器配置读取; 须先于各业务模块导入执行, 使模块级配置常量能读到 .env 值.
# 同名键以 .env 为准, 避免外层环境变量掩盖 .env 中的代理配置.
load_dotenv(Path(__file__).parent / ".env", override=True)

from routes.alpha_paint import router as paint_router
from routes.annotations import router as annotations_router
from routes.scoring import router as scoring_router
from routes.birefnet import router as birefnet_router
from routes.caption import router as caption_router
from routes.online_sources import router as sources_router
from routes.crop import router as crop_router
from routes.dedupe import router as dedupe_router
from routes.docs import router as docs_router
from routes.images import router as images_router
from routes.meta import datasets_router, jobs_router
from routes.ready import router as ready_router
from routes.settings import router as settings_router
from routes.settings import global_router as global_settings_router
from routes.storage import router as storage_router
from routes.tag_stats import router as tag_stats_router
from routes.tagging import router as tagging_router
from routes.tasks import router as tasks_router
from routes.tasks import archive_router as archived_router
from routes.video import router as video_router
from services.core.db import Database
from services.core.http import close_http_session
from services.core.jobs import JobManager
from services.core.logging import setup_logging
from services.core.storage import TaskRoot
from services.dataset.runtime import DatasetRegistry
from services.online_sources.framework.thumb_cache import ThumbCache
from services.state.tasks import TaskStore

# 访问日志专用 logger, 经根日志器统一格式化输出.
_ACCESS_LOG = logging.getLogger("web_annotator.access")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期: 启动时装配日志与运行时依赖, 关闭时释放.

    服务器配置直接经 ``ANNOTATOR_*`` 环境变量读取, 与各数据源模块自读环境变量
    的方式一致; 任务存储/任务运行时/任务管理器挂载到 ``app.state``, 供各路由经
    ``request.app.state`` 访问. 经 ``uvicorn server:app`` 命令启动时本生命周期完整执行.
    关闭时释放主事件循环持有的 HTTP 连接池.

    Args:
        app: FastAPI 应用实例, 其 ``state`` 用于承载全局依赖.

    Yields:
        None: 应用运行期间挂起; 关闭时释放网络会话.

    Callers:
        - ``server.py:`` (FastAPI ``lifespan=`` 参数传入, 由 ASGI 服务器调度)
    """
    raw_data_dir = os.environ.get("ANNOTATOR_DATA_DIR", "").strip()
    if not raw_data_dir:
        raise RuntimeError("缺少环境变量 ANNOTATOR_DATA_DIR")
    data_dir = Path(raw_data_dir).resolve()
    if not data_dir.is_dir():
        raise RuntimeError(f"任务根目录不存在: {data_dir}")
    thumbnail_size = int(os.environ.get("ANNOTATOR_THUMBNAIL_SIZE", "1280"))
    log_level = os.environ.get("ANNOTATOR_LOG_LEVEL", "info").strip()
    log_dir = (
        Path(os.environ["ANNOTATOR_LOG_DIR"]).resolve()
        if os.environ.get("ANNOTATOR_LOG_DIR", "").strip()
        else None
    )
    block_chinese_ua = os.environ.get("ANNOTATOR_BLOCK_CHINESE_UA", "").lower() in (
        "1",
        "true",
        "yes",
    )
    no_browser_cache = os.environ.get("ANNOTATOR_NO_BROWSER_CACHE", "").lower() in (
        "1",
        "true",
        "yes",
    )

    task_root = TaskRoot(data_dir)
    setup_logging(log_level, log_dir or task_root.log_dir)
    log = logging.getLogger("web_annotator")

    store = TaskStore(task_root)
    jobs = JobManager()
    registry = DatasetRegistry(
        task_root=task_root,
        thumbnail_size=thumbnail_size,
        job_manager=jobs,
    )
    thumb_cache = ThumbCache(
        Database.open(task_root.online_thumb_db),
        task_root.online_thumb_files,
    )
    await thumb_cache.start()

    app.state.task_root = task_root
    app.state.task_store = store
    app.state.datasets = registry
    app.state.jobs = jobs
    app.state.online_thumb_cache = thumb_cache
    app.state.block_chinese_ua = block_chinese_ua
    app.state.no_browser_cache = no_browser_cache

    log.info("任务根   : %s", data_dir)
    log.info("清单任务 : %s", len(store.list_entries()))
    if thumb_cache.enabled:
        log.info(
            "在线缩略图缓存: %s 条 / %s MB",
            thumb_cache.max_items,
            thumb_cache.max_bytes // (1024 * 1024),
        )
    else:
        log.info("在线缩略图缓存: 已禁用")
    if block_chinese_ua:
        log.info("UA 拦截  : 已启用(屏蔽 QQ/微信/国产浏览器)")
    if no_browser_cache:
        log.info("缓存禁用 : 已启用(响应附加 Cache-Control: no-store)")

    yield

    await thumb_cache.close()
    await close_http_session()


app = FastAPI(title="Image Annotator", version="3.1.0", lifespan=lifespan)

_PAGES = frozenset({
    "filter",
    "scoring",
    "dedupe",
    "crop",
    "paint",
    "tags",
    "tag-check",
    "caption",
    "ready",
    "video_extract",
})

_DS_PATH_RE = re.compile(r"^/(?:api/)?d/([^/]+)(?:/|$)")

_CHINESE_UA_PATTERNS = re.compile(
    r"QQBrowser|MQQBrowser|MicroMessenger|UCBrowser|UCWEB|"
    r"baidubrowser|Baidu(?!.*AppleWebKit)|"
    r"360SE|360EE|360Browser|"
    r"Sogou|MetaSr|Maxthon|LieBao|2345Explorer|Quark",
    re.IGNORECASE,
)

async def _block_chinese_ua_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    if not request.app.state.block_chinese_ua:
        return await call_next(request)
    ua = request.headers.get("user-agent", "")
    if _CHINESE_UA_PATTERNS.search(ua):
        resp = _read_asset("blocked.html")
        resp.status_code = 403
        return resp
    return await call_next(request)


def _read_asset(name: str) -> HTMLResponse:
    """读取 ``assets`` 目录下的静态页面.

    Args:
        name: ``assets`` 目录下的 HTML 文件名.

    Returns:
        HTMLResponse: 文件内容响应.

    Raises:
        FileNotFoundError: 文件缺失, 属于部署不完整, 不做静默降级.

    Callers:
        - ``server.py:_block_chinese_ua_middleware``
    """
    asset = Path(__file__).parent / "assets" / name
    return HTMLResponse(asset.read_text(encoding="utf-8"))


def _read_shell() -> HTMLResponse:
    """读取前端构建产物中的页面挂载壳.

    壳由 Vite 从 ``frontend/index.html`` 生成, 其中的脚本与样式引用已按
    ``base`` 重写, 服务端不再维护同构的手写模板.

    Returns:
        HTMLResponse: ``frontend/dist/index.html`` 的内容.

    Raises:
        FileNotFoundError: 尚未构建前端, 属于部署不完整, 不做静默降级.

    Callers:
        - ``server.py:index_page``
        - ``server.py:dataset_page``
    """
    shell = Path(__file__).parent / "frontend" / "dist" / "index.html"
    return HTMLResponse(shell.read_text(encoding="utf-8"))


@app.middleware("http")
async def bind_dataset_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """从路径解析任务名；须在清单中, 再按需加载运行时.

    写入 ``request.state.runtime``, 由下游 ``routes/deps.py:DatasetDep`` 注入.

    Args:
        request: 当前 HTTP 请求; 路径匹配 ``/d/{name}/...`` 时触发数据集绑定.
        call_next: ASGI 链中下一个中间件/路由处理器.

    Returns:
        Response: 下游响应; 任务名未知时返回 404 JSON.

    Callers:
        - ``server.py:`` (FastAPI ``@app.middleware`` 装饰器注册, 由 Starlette ASGI 框架调度)
    """
    m = _DS_PATH_RE.match(request.url.path)
    if m:
        name = m.group(1)
        store: TaskStore = request.app.state.task_store
        if not store.contains(name):
            return JSONResponse({"detail": f"未知任务: {name}"}, status_code=404)
        reg: DatasetRegistry = request.app.state.datasets
        request.state.runtime = await reg.ensure(name)
    return await call_next(request)


@app.middleware("http")
async def _ua_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    return await _block_chinese_ua_middleware(request, call_next)


@app.middleware("http")
async def _access_log_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """为每个 HTTP 请求记录统一访问日志.

    记录方法、路径、响应状态码与处理耗时, 输出到 ``web_annotator.access`` logger,
    经根日志器统一格式化, 供审计与性能观察。

    Args:
        request: 当前 HTTP 请求.
        call_next: ASGI 链中下一个中间件/路由处理器.

    Returns:
        Response: 下游响应, 原样透传.

    Callers:
        - ``server.py:`` (FastAPI ``@app.middleware`` 装饰器注册, 由 Starlette ASGI 框架调度)
    """
    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start) * 1000
    _ACCESS_LOG.info(
        "%s %s %d %.1fms",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


@app.middleware("http")
async def _no_browser_cache_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """按开关为所有响应附加 ``Cache-Control: no-store``.

    ``ANNOTATOR_NO_BROWSER_CACHE`` 启用时, 静态脚本/样式与页面响应均指示
    浏览器不写入缓存, 前端修改后普通刷新即生效, 无需手动强制刷新。

    Args:
        request: 当前 HTTP 请求.
        call_next: ASGI 链中下一个中间件/路由处理器.

    Returns:
        Response: 下游响应; 开关开启时已附加 no-store 头.

    Callers:
        - ``server.py:`` (FastAPI ``@app.middleware`` 装饰器注册, 由 Starlette ASGI 框架调度)
    """
    response = await call_next(request)
    if request.app.state.no_browser_cache:
        response.headers["Cache-Control"] = "no-store"
    return response


class ImageIdentityMiddleware:
    """给图片响应标注 identity 编码, 使 GZip 中间件跳过压缩.

    图片本身已是压缩格式, 再经 gzip 只增加 CPU 与事件循环占用。Starlette 的
    ``GZipMiddleware`` 对已带 ``Content-Encoding`` 的响应直接透传, 故在此对
    ``image/*`` 统一标注。

    Callers:
        - ``server.py:`` (经 ``app.add_middleware`` 注册)
    """

    def __init__(self, app) -> None:
        """保存下游 ASGI 应用.

        Args:
            app (ASGIApp): 下游应用.
        """
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        """在响应起始消息上补 Content-Encoding: identity.

        Args:
            scope (Scope): ASGI 作用域.
            receive (Receive): ASGI 接收通道.
            send (Send): ASGI 发送通道.

        Returns:
            None: 无返回值.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def mark(message: Message) -> None:
            """标注图片响应后继续发送.

            Args:
                message (Message): ASGI 响应消息.

            Returns:
                None: 无返回值.
            """
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if headers.get("content-type", "").startswith("image/"):
                    headers.setdefault("content-encoding", "identity")
            await send(message)

        await self.app(scope, receive, mark)


# 对超过阈值(默认 500)的响应启用 gzip, 避免小响应压缩反增开销。
# 使用 Starlette 内置 GZipMiddleware, 其基于 ASGI 直接改写响应头,
# 正确处理 Content-Length 与 Vary, 无需手写压缩逻辑。
# 图片标注中间件须先注册, 使其位于 GZip 内层, 压缩判断前即带上 identity。
app.add_middleware(ImageIdentityMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1000)


# 前端产物目录与 Vite 的 base(/static/app/) 一一对应: 挂载点即产物路径,
# 目录缺失时由 StaticFiles 在启动阶段报错, 不使用条件挂载掩盖缺产物。
app.mount(
    "/static/app",
    StaticFiles(directory=str(Path(__file__).parent / "frontend" / "dist")),
    name="static-app",
)

dataset_api = APIRouter(prefix="/api/d/{dataset}")
dataset_api.include_router(images_router)
dataset_api.include_router(annotations_router)
dataset_api.include_router(paint_router)
dataset_api.include_router(crop_router)
dataset_api.include_router(scoring_router)
dataset_api.include_router(tagging_router)
dataset_api.include_router(tag_stats_router)
dataset_api.include_router(caption_router)
dataset_api.include_router(dedupe_router)
dataset_api.include_router(ready_router)
dataset_api.include_router(sources_router)
dataset_api.include_router(birefnet_router)
dataset_api.include_router(video_router)
dataset_api.include_router(settings_router)

app.include_router(dataset_api)
app.include_router(global_settings_router)
app.include_router(tasks_router)
app.include_router(archived_router)
app.include_router(datasets_router)
app.include_router(jobs_router)
app.include_router(docs_router)
app.include_router(storage_router)


@app.get("/")
def index_page() -> HTMLResponse:
    """任务与文档首页.

    Returns:
        HTMLResponse: 单页应用挂载页; 页面标题由前端按路由设置.

    Callers:
        - ``frontend/src/components/Nav.tsx:Nav`` (业务页"首页"标签链接)
        - ``frontend/src/main.tsx`` (首页挂载)
    """
    return _read_shell()


@app.get("/storage")
def storage_page() -> HTMLResponse:
    """全局存储管理页.

    Returns:
        HTMLResponse: 单页应用挂载页; 页面标题由前端按路由设置.

    Callers:
        - ``frontend/src/components/Nav.tsx:Nav`` (存储入口)
        - ``frontend/src/pages/index/IndexPage.tsx`` (首页存储入口)
        - ``frontend/src/main.tsx`` (存储页挂载)
    """
    return _read_shell()


@app.get("/d/{dataset}")
def dataset_root_redirect(dataset: str) -> RedirectResponse:
    """任务根路径重定向到筛选页.

    Args:
        dataset: 任务名; 须已在任务清单中(由 ``bind_dataset_middleware`` 校验).

    Returns:
        RedirectResponse: 302 重定向到 ``/d/{dataset}/filter``.
    """
    return RedirectResponse(url=f"/d/{dataset}/filter", status_code=302)


@app.get("/d/{dataset}/thumb/{filename}")
async def dataset_thumb(request: Request, dataset: str, filename: str) -> FileResponse:
    """返回数据集的 AVIF 缩略图文件, 缺失时即时生成.

    Callers:
        - ``frontend/src/pages/index/TaskBoard.tsx``
        - ``frontend/src/lib/api.ts``
    """
    store: TaskStore = request.app.state.task_store
    if not store.contains(dataset):
        raise HTTPException(404, f"未知任务: {dataset}")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(400, "非法文件名")
    rt = await request.app.state.datasets.ensure(dataset)
    thumb = rt.thumbnailer
    path = thumb.thumb_dir / filename
    if not path.is_file():
        rel = thumb.find_rel_path(filename)
        if rel is not None:
            await thumb.ensure_async(rel)
    if not path.is_file():
        raise HTTPException(404, "缩略图不存在")
    return FileResponse(path, media_type="image/avif", headers={"Cache-Control": "no-store"})


@app.get("/d/{dataset}/{page}", response_model=None)
def dataset_page(dataset: str, page: str) -> HTMLResponse | RedirectResponse:
    """业务页面. 任务名须已在清单中(中间件校验).

    Args:
        dataset: 任务名; 须已在任务清单中(由 ``bind_dataset_middleware`` 校验).
        page: 业务页标识; 须在 ``_PAGES`` 中, ``tagging`` 重定向到 ``tags``.

    Returns:
        HTMLResponse | RedirectResponse: 统一的单页应用挂载页; ``tagging`` 返回 302 重定向, 未知页抛 404.

    Callers:
        - ``frontend/src/components/Nav.tsx:Nav`` (功能标签链接)
    """
    if page == "tagging":
        return RedirectResponse(url=f"/d/{dataset}/tags", status_code=302)
    if page not in _PAGES:
        raise HTTPException(404, f"未知页面: {page}")
    return _read_shell()
