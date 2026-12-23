"""全局存储管理: 扫描任务根与各数据集的磁盘占用.

Callers:
    - ``server.py:`` : 路由器装配.
    - ``frontend/src/pages/storage/storageApi.ts`` : 提交扫描任务.
"""

from __future__ import annotations

import logging
import threading

from fastapi import APIRouter, Request

from routes.deps import jobs
from services.core.jobs import EmitFn
from services.dataset.storage import scan_storage
from services.models import JobSnapshot, JobSubmitResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/storage", tags=["storage"])


@router.post("/scan")
async def scan(request: Request) -> JobSubmitResponse:
    """提交全局存储扫描长任务.

    扫描任务根下全部数据集与保留目录, 逐数据集回传进度; 结果经任务快照的
    ``result`` 字段返回, 前端通过 SSE 订阅终态。

    Args:
        request (Request): FastAPI 请求对象, 由路由参数注入。

    Returns:
        JobSubmitResponse: 含 job_id 的提交回执。

    Callers:
        - ``frontend/src/pages/storage/storageApi.ts:startStorageScan``
    """
    store = request.app.state.task_store
    registered = {entry.name for entry in store.list_entries()}
    cancelled = threading.Event()

    def run(emit: EmitFn):
        """在工作线程执行扫描并回传进度.

        Args:
            emit (EmitFn): 线程安全的进度发布回调.

        Returns:
            StorageReport | None: 扫描结果; 取消时为 None.

        Callers:
            - ``services/core/jobs.py:JobManager._execute``
        """

        def progress(current: str, done: int, total: int) -> None:
            """发布单个数据集的扫描进度.

            Args:
                current (str): 当前扫描对象名; 空字符串表示全部完成.
                done (int): 已完成数据集数.
                total (int): 待扫描数据集总数.

            Returns:
                None

            Callers:
                - ``routes/storage.py:run`` (作为 ``progress`` 回调传入 ``scan_storage``)
            """
            emit(
                JobSnapshot(
                    status="running",
                    kind="storage",
                    message=f"正在统计 {current}" if current else "统计完成",
                    done=done,
                    total=total,
                    current=current,
                )
            )

        report = scan_storage(
            store.task_root,
            registered,
            progress=progress,
            cancelled=cancelled.is_set,
        )
        if cancelled.is_set():
            emit(JobSnapshot(status="cancelled", kind="storage", message="已取消"))
            return None
        return report

    job_id = await jobs(request).submit(
        kind="storage",
        group="storage",
        dataset="",
        run=run,
        cancel_fn=cancelled.set,
    )
    logger.info("存储扫描已提交 job_id=%s", job_id)
    return JobSubmitResponse(ok=True, job_id=job_id)
