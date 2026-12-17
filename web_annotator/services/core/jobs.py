"""长任务编排: asyncio.Lock 串行, 同步任务交给线程执行, 协程任务直接在事件循环执行,
Server-Sent Events 推送进度.

Callers:
    - ``routes/meta.py:find_active_job``
    - ``routes/meta.py:job_events``
    - ``routes/meta.py:job_cancel``
    - ``routes/scoring.py:start`` (via ``submit``)
    - ``routes/tagging.py:start`` (via ``submit``)
    - ``routes/dedupe.py:scan_duplicates`` (via ``submit``)
    - ``routes/tag_stats.py:clean``
    - ``routes/tag_stats.py:batch_edit`` (via ``submit``)
    - ``routes/online_sources.py:batch_start``
    - ``routes/online_sources.py:refresh_metadata`` (via ``submit``)
    - ``routes/birefnet.py:mask_generate`` (via ``submit``)
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

from services.models import JobResult, JobSnapshot

# 长任务编排模块日志
logger = logging.getLogger(__name__)

TERMINAL = frozenset({"done", "error", "cancelled"})

EmitFn = Callable[[JobSnapshot], None]
RunFn = (
    Callable[[EmitFn], JobResult | None]
    | Callable[[EmitFn], Awaitable[JobResult | None]]
)


@dataclass
class JobProgress:
    """长任务进度: 状态、计数、当前文件与日志.

    Attributes:
        status (str): ``idle`` / ``running`` / ``done`` / ``error`` / ``cancelled``.
        phase (str): 阶段标记, 供前端切换不确定进度动画.
        total (int): 总工作量.
        done (int): 已完成工作量.
        ok (int): 成功处理数量.
        skipped (int): 跳过数量.
        failed (int): 失败数量.
        current (str): 当前处理的相对路径.
        message (str): 用户可见的状态消息.
        logs (list[str]): 日志行, 上限 400, 推送最近 80 条.
        cancel_requested (bool): 是否已请求取消.
        result (JobResult | None): 任务终态携带的结果对象.

    Callers:
        - ``services/analysis/wd14.py:run_batch`` / ``build_cache``
        - ``services/analysis/scoring.py:run_scoring``
        - ``services/analysis/caption.py:run_caption``
        - ``services/online_sources/batch.py:run_batch``
        - ``routes/tagging.py:start``
        - ``routes/scoring.py:start`` / ``start_cache``
        - ``routes/caption.py:start``
        - ``routes/dedupe.py:scan_duplicates``
        - ``routes/tag_stats.py:clean`` / ``batch_edit`` / ``embedding_query`` / ``concept_query``
        - ``routes/online_sources.py:refresh_metadata``
    """

    status: str = "idle"
    phase: str = "idle"
    total: int = 0
    done: int = 0
    ok: int = 0
    skipped: int = 0
    failed: int = 0
    current: str = ""
    message: str = ""
    logs: list[str] = field(default_factory=list)
    cancel_requested: bool = False
    result: JobResult | None = None

    def snapshot(self) -> JobSnapshot:
        """导出进度快照.

        Returns:
            JobSnapshot: 当前进度与最近 80 条日志, 供长任务 SSE 推送.

        Callers:
            - ``routes/tagging.py:start``
            - ``routes/scoring.py:start`` / ``start_cache``
            - ``routes/caption.py:start``
            - ``routes/dedupe.py:scan_duplicates``
        """
        total, done = self.total, self.done
        pct = round(100.0 * done / total, 1) if total > 0 else 0.0
        if self.status == "done" and total > 0:
            pct = 100.0
        return JobSnapshot(
            status=self.status,
            phase=self.phase,
            total=total,
            done=done,
            pct=pct,
            skipped=self.skipped,
            ok=self.ok,
            failed=self.failed,
            current=self.current,
            message=self.message,
            logs=list(self.logs[-80:]),
            cancel_requested=self.cancel_requested,
            result=self.result,
        )

    def log(self, line: str) -> None:
        """追加日志行, 超过上限时截断旧记录.

        Args:
            line (str): 日志行文本.

        Callers:
            - ``services/analysis/wd14.py:run_batch`` / ``build_cache``
            - ``services/analysis/scoring.py:run_scoring``
            - ``services/analysis/caption.py:run_caption`` (经 ``partial``)
        """
        self.logs.append(line)
        if len(self.logs) > 400:
            self.logs = self.logs[-300:]


@dataclass
class Job:
    """单个长任务: 执行函数、分组归属与最新快照.

    Callers:
        - ``services/core/jobs.py:JobManager``
    """

    id: str
    kind: str
    group: str
    dataset: str
    run: RunFn = field(repr=False)
    latest: JobSnapshot = field(default_factory=lambda: JobSnapshot(status="queued"))
    event: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_fn: Callable[[], None] | None = None


@dataclass
class _GroupState:
    """单个互斥分组的调度状态.

    Attributes:
        queue (deque[Job]): 等待执行的任务, 按提交顺序排列.
        running (Job | None): 正在执行的任务.
        worker (asyncio.Task | None): 顺序消费队列的协程任务.

    Callers:
        - ``services/core/jobs.py:JobManager``
    """

    queue: deque[Job] = field(default_factory=deque)
    running: Job | None = None
    worker: asyncio.Task | None = None


class JobManager:
    """全局长任务管理器.

    通过 ``group`` 参数实现互斥分组: 同一组内任务按提交顺序串行, 不同组之间可并行.

    Callers:
        - ``server.py:main`` (挂到 ``app.state.jobs``)
        - ``routes/meta.py:find_active_job`` / `job_events` / `job_cancel`
    """

    def __init__(self) -> None:
        """初始化分组调度状态与任务表.

        Returns:
            None

        Callers:
            - ``server.py:main``
        """
        self._groups: dict[str, _GroupState] = {}
        self._jobs: dict[str, Job] = {}

    def get(self, job_id: str) -> Job | None:
        """按 id 取任务.

        Args:
            job_id: 任务 ID.

        Returns:
            Job | None: 任务对象; 不存在时为 None.

        Callers:
            - ``routes/meta.py:job_events``
        """
        return self._jobs.get(job_id)

    def find_active(
        self,
        *,
        dataset: str | None = None,
        kind: str | None = None,
    ) -> Job | None:
        """找最近一个未结束任务(刷新后重连).

        Args:
            dataset: 数据集名过滤; None 表示不限.
            kind: 任务类型过滤; None 表示不限.

        Returns:
            Job | None: 最近一个未结束任务; 无则 None.

        Callers:
            - ``routes/meta.py:find_active_job``
            - ``routes/online_sources.py:_submit_video_download`` / `batch_start` / `batch_params`
        """
        found: Job | None = None
        for job in self._jobs.values():
            if job.latest.status in TERMINAL:
                continue
            if dataset is not None and job.dataset != dataset:
                continue
            if kind is not None and job.kind != kind:
                continue
            found = job
        return found

    async def submit(
        self,
        *,
        kind: str,
        group: str,
        dataset: str,
        run: RunFn,
        cancel_fn: Callable[[], None] | None = None,
    ) -> str:
        """
        提交长任务, 立即返回 job_id.

        声明为协程: 内部用 ``loop.create_task`` 注册后台执行, 须在事件循环中
        调用; ``async`` 签名将此隐式契约显式化, 防止同步调用方在线程池中触发
        ``no running event loop``.

        Args:
            kind: 任务类型标识(aesthetic / tagging / dedupe_scan / tag_clean).
            dataset: 数据集名称.
            group: 互斥分组名, 同组内任务串行执行.
            run: 同步或异步可调用对象, 签名 ``run(emit)``; ``emit(JobSnapshot)`` 在同步
                任务中可从工作线程调用.
            cancel_fn: 协作取消回调.

        Returns:
            str: 任务 ID.

        Callers:
            - ``services/dataset/runtime.py:DatasetRegistry.ensure``
            - ``routes/scoring.py:start``
            - ``routes/tagging.py:start``
            - ``routes/dedupe.py:scan_duplicates``
            - ``routes/tag_stats.py:clean``
            - ``routes/tag_stats.py:batch_edit``
            - ``routes/online_sources.py:batch_start``
            - ``routes/online_sources.py:refresh_metadata``
            - ``routes/birefnet.py:mask_generate``
        """
        job_id = uuid.uuid4().hex
        job = Job(
            id=job_id,
            kind=kind,
            group=group,
            dataset=dataset,
            run=run,
            latest=JobSnapshot(
                status="queued",
                kind=kind,
                dataset=dataset,
                job_id=job_id,
            ),
            cancel_fn=cancel_fn,
        )
        self._jobs[job_id] = job
        state = self._groups.get(group)
        if state is None:
            state = _GroupState()
            self._groups[group] = state
        state.queue.append(job)
        self._refresh_waiting(state)
        if state.worker is None:
            state.worker = asyncio.get_running_loop().create_task(self._drain(group, state))
        logger.info("提交任务 kind=%s group=%s dataset=%s job_id=%s", kind, group, dataset, job_id)
        return job_id

    def cancel(self, job_id: str) -> JobSnapshot:
        """请求协作取消.

        尚未开始执行的排队任务直接置为 ``cancelled``; 运行中的任务仅置
        ``cancel_requested``, 由业务循环协作退出.

        Args:
            job_id: 任务 ID.

        Returns:
            JobSnapshot: 取消后的最新快照.

        Raises:
            KeyError: 任务不存在.

        Callers:
            - ``routes/meta.py:job_cancel``
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.latest.status in TERMINAL:
            return job.latest
        if job.latest.status == "queued":
            state = self._groups[job.group]
            state.queue.remove(job)
            snap = job.latest.model_copy(
                update={
                    "status": "cancelled",
                    "cancel_requested": True,
                    "message": "已在等待执行时取消",
                }
            )
            self._publish(job, snap)
            logger.info("任务在排队时取消 kind=%s dataset=%s job_id=%s", job.kind, job.dataset, job_id)
            return snap
        if job.cancel_fn is not None:
            job.cancel_fn()
        logger.info("请求取消任务 kind=%s dataset=%s job_id=%s", job.kind, job.dataset, job_id)
        snap = job.latest.model_copy(
            update={
                "cancel_requested": True,
                "message": job.latest.message or "正在取消…",
            }
        )
        self._publish(job, snap)
        return snap

    def _refresh_waiting(self, state: _GroupState) -> None:
        """刷新组内排队任务的等待说明.

        等待说明指向组内正在执行的任务, 无执行中任务时为等待执行; 任务入队与
        开始执行时调用, 使排队快照始终反映阻塞原因.

        Args:
            state (_GroupState): 分组调度状态.

        Returns:
            None

        Callers:
            - ``services/core/jobs.py:JobManager.submit``
            - ``services/core/jobs.py:JobManager._drain``
        """
        message = (
            f"等待 {state.running.kind} 任务完成（{state.running.dataset}）"
            if state.running is not None
            else "等待执行"
        )
        for job in state.queue:
            if job.latest.message != message:
                self._publish(job, job.latest.model_copy(update={"message": message}))

    def _publish(self, job: Job, snap: JobSnapshot) -> None:
        """写入最新快照并唤醒 SSE 等待方.

        Args:
            job: 任务对象.
            snap: 待发布的快照.

        Returns:
            None
        Callers:
            - ``services/core/jobs.py:JobManager._execute``
            - ``services/core/jobs.py:JobManager.cancel``
            - ``services/core/jobs.py:JobManager._refresh_waiting``
        """
        payload = snap.model_copy(
            update={
                "job_id": snap.job_id or job.id,
                "kind": snap.kind or job.kind,
                "dataset": snap.dataset or job.dataset,
            }
        )
        job.latest = payload
        logger.debug("任务进度 kind=%s job_id=%s status=%s", job.kind, job.id, payload.status)
        job.event.set()

    def _emit_from_thread(
        self,
        loop: asyncio.AbstractEventLoop,
        job: Job,
        snap: JobSnapshot,
    ) -> None:
        """工作线程安全地回传进度.

        Args:
            loop: 事件循环(用于线程安全回调).
            job: 任务对象.
            snap: 待发布的快照.

        Returns:
            None
        Callers:
            - ``services/core/jobs.py:JobManager._execute``
        """
        loop.call_soon_threadsafe(self._publish, job, snap)

    async def _drain(self, group: str, state: _GroupState) -> None:
        """按提交顺序串行执行组内任务.

        每取出一项前刷新其余等待者的说明; 队列耗尽后清理分组调度状态.

        Args:
            group (str): 互斥分组名.
            state (_GroupState): 分组调度状态.

        Returns:
            None

        Callers:
            - ``services/core/jobs.py:JobManager.submit``
        """
        while state.queue:
            job = state.queue.popleft()
            state.running = job
            self._refresh_waiting(state)
            await self._execute(job)
        state.running = None
        state.worker = None
        del self._groups[group]

    async def _execute(self, job: Job) -> None:
        """执行单个任务并发布终态.

        Args:
            job (Job): 待执行的任务.

        Returns:
            None

        Callers:
            - ``services/core/jobs.py:JobManager._drain``
        """
        loop = asyncio.get_running_loop()

        def emit(snap: JobSnapshot) -> None:
            """线程安全发布快照.

            Args:
                snap (JobSnapshot): 待发布的快照.

            Returns:
                None

            Callers:
                - ``services/core/jobs.py:JobManager._execute`` (作为 ``emit`` 回调传入 ``run``)
            """
            self._emit_from_thread(loop, job, snap)

        self._publish(job, job.latest.model_copy(update={"status": "running", "message": ""}))
        logger.info("任务开始运行 kind=%s dataset=%s job_id=%s", job.kind, job.dataset, job.id)

        try:
            if inspect.iscoroutinefunction(job.run):
                result = await job.run(emit)
            else:
                result = await asyncio.to_thread(job.run, emit)
        except Exception as e:
            self._publish(
                job,
                JobSnapshot(
                    status="error",
                    message=str(e),
                    kind=job.kind,
                    dataset=job.dataset,
                ),
            )
            logger.error(
                "任务执行失败 kind=%s dataset=%s job_id=%s: %s",
                job.kind,
                job.dataset,
                job.id,
                e,
            )
            return

        final = job.latest
        if final.status not in TERMINAL:
            self._publish(
                job,
                final.model_copy(
                    update={
                        "status": "done",
                        "result": result,
                    }
                ),
            )
            logger.info("任务完成 kind=%s dataset=%s job_id=%s", job.kind, job.dataset, job.id)

    async def event_stream(self, job_id: str) -> AsyncIterator[str]:
        """异步生成 Server-Sent Events 文本块.

        Args:
            job_id: 任务 ID.

        Returns:
            AsyncIterator[str]: SSE 文本块迭代器.

        Callers:
            - ``routes/meta.py:job_events``
        """
        job = self._jobs.get(job_id)
        if job is None:
            yield _sse(
                JobSnapshot(status="error", message="任务不存在", job_id=job_id)
            )
            return

        last_sent: JobSnapshot | None = None
        while True:
            snap = job.latest
            if snap != last_sent:
                yield _sse(snap)
                last_sent = snap
                if snap.status in TERMINAL:
                    return
            job.event.clear()
            if job.latest != last_sent:
                continue
            await job.event.wait()


def _sse(data: JobSnapshot) -> str:
    """序列化为 SSE ``data:`` 行.

    Args:
        data: 任务快照.

    Returns:
        str: SSE 文本块.
    Callers:
        - ``services/core/jobs.py:JobManager.event_stream``
    """
    return f"data: {data.model_dump_json()}\n\n"
