"""B 站动态 / 视频评论拉取、解析与图片代理.

基于专业库 ``bilibili-api`` (https://github.com/Nemo2011/bilibili-api) 免登录
按游标分页拉取用户动态: ``User.get_dynamics_new`` (``web-dynamic/v1/feed/space``),
库自动处理 buvid 会话、WBI 签名与 dm 设备指纹, 规避手写 requests 调用被
-352/412 风控的问题。单条详情 (下载时需要按动态 ID 取图) 经由桌面版接口
``web-dynamic/desktop/v1/detail``, 免登录稳定可用。

视频评论经同库的 ``comment.get_comments_lazy`` (``x/v2/reply/wbi/main``)
拉取, 库统一处理 WBI 签名; 评论图片与动态图片共用 B 站 CDN 与 Referer。

本模块是 ``services.online_sources.bilibili`` 子包的在线来源实现, 供筛选页的
``BilibiliSource`` / ``BilibiliCommentSource`` 使用; 图片经 ``fetch_bili_bytes``
带 B 站 Referer 拉取, 兼容浏览器防盗链代理。

Callers:
    - ``services/online_sources/bilibili/source.py:``
    - ``routes/online_sources.py:proxy_image`` (图片代理)
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from bilibili_api import comment, user
from bilibili_api.comment import CommentResourceType, OrderType
from bilibili_api.exceptions import NetworkException, ResponseCodeException

from services.core.http import DEFAULT_UA, NetworkError, http_session
from services.online_sources.bilibili.models import (
    Author,
    CommentRecord,
    DynamicRecord,
    ImageInfo,
    StatInfo,
    TopicInfo,
    VideoInfo,
)

logger = logging.getLogger(__name__)

# 转发链递归解析的最大深度, 防止异常深链造成栈溢出
MAX_FORWARD_DEPTH = 8

# feed 接口在风控/限流时偶发返回空心响应 (无 items 且无 offset), 与真实末页
# 结构一致、无法单次区分; 空响应的连续确认交由有记忆的调用方 (批量下载)
# 完成, 本模块如实上报 (records, next_offset, has_more), 不自行判定抓完

# 风控/限流的业务错误码, 视为瞬时异常退避重试 (如 -352 风控校验失败)
TRANSIENT_CODES = frozenset({-352, -509, -799})

# 需要过滤的条目类型: 直播推荐卡片并非用户主动发布的动态
FILTER_TYPES = {"DYNAMIC_TYPE_LIVE_RCMD"}

# 桌面版详情接口: 免登录稳定可用; 库的 ``Dynamic.get_info`` 所用的 v1 detail
# 接口在未登录会话下会被 412 风控拦截, 故单条详情改用此接口
_DESKTOP_DETAIL_API = "https://api.bilibili.com/x/polymer/web-dynamic/desktop/v1/detail"

# 视频信息接口: 免登录可用, 供视频帖补齐发布时间
_VIDEO_VIEW_API = "https://api.bilibili.com/x/web-interface/view"

_BILI_HEADERS = {
    "user-agent": DEFAULT_UA,
    "referer": "https://www.bilibili.com/",
    "accept": "application/json, text/plain, */*",
}

# 动态 ID -> 解析后的记录, 供下载时按 ID 取图, 避免重复请求
_dynamic_cache: dict[str, DynamicRecord] = {}

# 评论 rpid -> 解析后的评论, 供下载元数据重建与筛选复用, 避免重复请求
_comment_cache: dict[str, CommentRecord] = {}


async def _desktop_detail(
    dynamic_id: str, *, retries: int = 3, base_sleep: float = 3.0
) -> dict | None:
    """免登录获取单条动态完整详情 (桌面版接口, 带退避重试).

    Args:
        dynamic_id (str): 动态 ID (id_str)。
        retries (int): 网络/风控异常退避重试次数, 默认 3。
        base_sleep (float): 首次退避秒数, 之后指数递增, 默认 3.0。

    Returns:
        dict | None: ``data.item`` 动态条目 (``modules`` 为 list 格式);
            该 id 属于桌面版接口不支持的动态类型 (如专栏/笔记, 接口返回
            -1024) 时返回 None。

    Raises:
        RuntimeError: 重试耗尽或接口返回其他非 0 code。

    Callers:
        - ``services/online_sources/bilibili/client.py:resolve_record``
    """
    async def fetch() -> dict | None:
        """单次请求桌面版动态详情: ``data.item`` 条目, code=-1024 时为 None."""
        resp = await http_session().get(
            _DESKTOP_DETAIL_API,
            headers=_BILI_HEADERS,
            params={"id": dynamic_id, "timezone_offset": str(-480)},
            timeout=30.0,
        )
        resp.raise_for_status()
        data = resp.json()
        code = data.get("code")
        if code == -1024:
            return None
        if code != 0:
            raise RuntimeError(f"code={code} message={data.get('message')}")
        return (data.get("data") or {}).get("item") or {}

    return await _retry_coro(
        fetch,
        what=f"详情 {dynamic_id}",
        retries=retries,
        base_sleep=base_sleep,
        is_transient=lambda _exc: True,
    )


async def _retry_coro(
    factory: Callable[[], Awaitable[Any]], *, what: str, retries: int = 3,
    base_sleep: float = 3.0,
    is_transient: Callable[[Exception], bool] | None = None,
) -> Any:
    """对间歇性网络/风控异常退避重试接口调用.

    未登录会话存在间歇性风控: 请求偶发被 412 拒绝 (库抛 ``NetworkException``),
    或 API 返回业务错误码 (``ResponseCodeException``, 如 -352), 等待冷却后
    自动恢复。默认仅对网络类异常重试; ``is_transient`` 可扩展判定规则 (如
    把风控业务码视为瞬时异常), 重试耗尽后抛出最后一次异常, 不吞没错误。

    Args:
        factory: 无参异步可调用, 返回接口结果。
        what (str): 请求描述, 用于提示信息。
        retries (int): 最大尝试次数 (含首次), 默认 3。
        base_sleep (float): 首次退避秒数, 之后指数递增, 默认 3.0。
        is_transient: 额外判定异常是否为瞬时可重试的可调用对象, 默认 None。

    Returns:
        Any: ``factory`` 的返回值。

    Raises:
        NetworkException: 重试耗尽后最后一次网络异常。
    Callers:
        - ``services/online_sources/bilibili/client.py:fetch_dynamics``
        - ``services/online_sources/bilibili/client.py:_desktop_detail``
    """
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return await factory()
        except (NetworkException, NetworkError) as exc:
            last_exc = exc
        except Exception as exc:
            if is_transient is None or not is_transient(exc):
                raise
            last_exc = exc
        if attempt < retries:
            wait = base_sleep * (2 ** (attempt - 1))
            logger.warning(
                "%s 请求失败 (%s), %.0f 秒后重试 (%d/%d)...",
                what,
                last_exc,
                wait,
                attempt,
                retries - 1,
            )
            await asyncio.sleep(wait)
    raise last_exc or RuntimeError(f"{what} 重试失败")


def _norm_url(url: str | None) -> str | None:
    """将协议相对 URL (``//``) 补全为 https.

    Args:
        url (str | None): 原始 URL。

    Returns:
        str | None: 规范化后的 URL; 空值原样返回。
    Callers:
        - ``services/online_sources/bilibili/client.py:_extract_images``
        - ``services/online_sources/bilibili/client.py:_extract_topic``
        - ``services/online_sources/bilibili/client.py:_extract_video``
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    if not url:
        return None
    if url.startswith("//"):
        return "https:" + url
    return url


def _find_module(item: dict[str, Any], key: str) -> dict[str, Any] | None:
    """从动态条目中按模块名取模块, 兼容 dict 与 list 两种 modules 格式.

    Args:
        item (dict[str, Any]): 原始动态条目 (v1 或 desktop 格式).
        key (str): 模块名.

    Returns:
        dict[str, Any] | None: 命中的模块; 不存在时返回 None.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    modules = item.get("modules")
    if isinstance(modules, dict):
        return modules.get(key)
    if isinstance(modules, list):
        for module in modules:
            if not isinstance(module, dict):
                continue
            value = module.get(key)
            if value:
                return value
    return None


def _extract_author(module_author: dict[str, Any] | None) -> Author | None:
    """提取作者信息 (mid / name / 发布时间), 兼容 v1 与 desktop 两种布局.

    Args:
        module_author (dict[str, Any] | None): 原始作者模块.

    Returns:
        Author | None: 作者信息; mid 与 name 均缺失时返回 None.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    if not isinstance(module_author, dict):
        return None
    author = module_author.get("user") or {}
    mid = module_author.get("mid") or author.get("mid")
    name = module_author.get("name") or author.get("name")
    if mid is None and name is None:
        return None
    return Author(
        mid=mid,
        name=name,
        pub_ts=module_author.get("pub_ts") or module_author.get("pub_time"),
    )


def _extract_text(module_dynamic: dict[str, Any] | None) -> str:
    """提取动态正文文本, 兼容多种载体.

    Args:
        module_dynamic (dict[str, Any] | None): 原始动态模块.

    Returns:
        str: 正文文本 (空白折叠为单空格); 无文本时返回空串.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    text = ""
    if not isinstance(module_dynamic, dict):
        return text
    desc = module_dynamic.get("desc") or {}
    text = (desc.get("text") or "").strip()
    if not text:
        major = module_dynamic.get("major") or {}
        opus = major.get("opus") or {}
        text = ((opus.get("summary") or {}).get("text") or "").strip()
        if not text:
            text = (opus.get("title") or "").strip()
    return re.sub(r"\s+", " ", text).strip()


def _extract_images(module_dynamic: dict[str, Any] | None) -> list[ImageInfo]:
    """提取图片原图列表 (URL 无 ``@`` 缩略图后缀).

    Args:
        module_dynamic (dict[str, Any] | None): 原始动态模块.

    Returns:
        list[ImageInfo]: 图片信息列表; 无图时返回空列表.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    if not isinstance(module_dynamic, dict):
        return []
    images: list[ImageInfo] = []
    major = module_dynamic.get("major") or {}
    opus = major.get("opus") or {}
    for pic in opus.get("pics") or []:
        url = _norm_url(pic.get("url"))
        if url:
            images.append(
                ImageInfo(
                    url=url, width=pic.get("width"), height=pic.get("height")
                )
            )
    dyn_draw = module_dynamic.get("dyn_draw") or {}
    for pic in dyn_draw.get("items") or []:
        url = _norm_url(pic.get("src"))
        if url:
            images.append(
                ImageInfo(
                    url=url, width=pic.get("width"), height=pic.get("height")
                )
            )
    return images


def _extract_video(module_dynamic: dict[str, Any] | None) -> VideoInfo | None:
    """提取视频动态的稿件信息.

    Args:
        module_dynamic (dict[str, Any] | None): 原始动态模块.

    Returns:
        VideoInfo | None: 视频稿件信息; 非视频动态时返回 None.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    if not isinstance(module_dynamic, dict):
        return None
    major = module_dynamic.get("major") or {}
    for source in (major.get("archive"), module_dynamic.get("dyn_archive")):
        if not isinstance(source, dict):
            continue
        return VideoInfo(
            bvid=source.get("bvid"),
            title=source.get("title"),
            cover=_norm_url(source.get("cover")),
            duration_text=source.get("duration_text"),
            play=(source.get("stat") or {}).get("play"),
        )
    return None


def _extract_topic(module_dynamic: dict[str, Any] | None) -> TopicInfo | None:
    """提取动态话题信息 (v1 格式, 话题在 module_dynamic.topic).

    Args:
        module_dynamic (dict[str, Any] | None): 原始动态模块.

    Returns:
        TopicInfo | None: 话题信息; 无有效话题时返回 None.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    if not isinstance(module_dynamic, dict):
        return None
    topic = module_dynamic.get("topic")
    if not isinstance(topic, dict) or not topic.get("name"):
        return None
    return TopicInfo(
        id=topic.get("id"),
        name=topic["name"],
        jump_url=_norm_url(topic.get("jump_url")),
    )


def _extract_stat(module_stat: dict[str, Any] | None) -> StatInfo | None:
    """提取点赞 / 评论 / 转发计数.

    Args:
        module_stat (dict[str, Any] | None): 原始统计模块.

    Returns:
        StatInfo | None: 统计信息; 三项计数均缺失时返回 None.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    if not isinstance(module_stat, dict):
        return None
    counts: dict[str, int | None] = {}
    for key in ("like", "comment", "forward"):
        item = module_stat.get(key)
        counts[key] = (item or {}).get("count") if isinstance(item, dict) else None
    if all(value is None for value in counts.values()):
        return None
    return StatInfo(
        like=counts["like"],
        comment=counts["comment"],
        forward=counts["forward"],
    )


def _forwarded_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """定位转发动态的原始条目.

    Args:
        item (dict[str, Any]): 原始动态条目.

    Returns:
        dict[str, Any] | None: 被转发的原始条目; 非转发动态时返回 None.

    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
    """
    orig = item.get("orig")
    if isinstance(orig, dict):
        return orig
    module_dynamic = _find_module(item, "module_dynamic") or {}
    forward = module_dynamic.get("dyn_forward") or {}
    inner = forward.get("item")
    return inner if isinstance(inner, dict) else None


def _parse_item(item: dict[str, Any], depth: int = 0) -> DynamicRecord | None:
    """将一条动态条目解析为统一模型, 转发动态递归展开.

    Args:
        item (dict): 原始动态条目 (v1 或 desktop 格式)。
        depth (int): 当前递归深度, 内部使用。

    Returns:
        DynamicRecord | None: 解析结果; 条目无效或超深时返回 None。
    Callers:
        - ``services/online_sources/bilibili/client.py:_parse_item``
        - ``services/online_sources/bilibili/client.py:fetch_dynamics``
        - ``services/online_sources/bilibili/client.py:resolve_record``
    """
    if not isinstance(item, dict) or depth > MAX_FORWARD_DEPTH:
        return None
    dynamic_id = item.get("id_str")
    if not dynamic_id:
        return None

    module_author = _find_module(item, "module_author")
    module_dynamic = _find_module(item, "module_dynamic") or {}
    module_desc = _find_module(item, "module_desc") or {}
    module_topic = _find_module(item, "module_topic")
    module_stat = _find_module(item, "module_stat")

    text = (module_desc.get("text") or "").strip() or _extract_text(module_dynamic)

    # 话题: v1 格式在 module_dynamic.topic, desktop 格式在 module_topic 模块
    topic = _extract_topic(module_dynamic)
    if topic is None and isinstance(module_topic, dict) and module_topic.get("name"):
        topic = TopicInfo(
            id=module_topic.get("id"),
            name=module_topic["name"],
            jump_url=_norm_url(module_topic.get("jump_url")),
        )

    record = DynamicRecord(
        id=dynamic_id,
        type=item.get("type"),
        author=_extract_author(module_author),
        pub_ts=(module_author or {}).get("pub_ts"),
        text=re.sub(r"\s+", " ", text).strip(),
        topic=topic,
        images=_extract_images(module_dynamic),
        video=_extract_video(module_dynamic),
        stat=_extract_stat(module_stat),
    )

    inner = _forwarded_item(item)
    if inner is not None:
        record.forwarded = _parse_item(inner, depth + 1)
    return record


async def fetch_dynamics(
    uid: int, *, offset: str = ""
) -> tuple[list[DynamicRecord], str, bool]:
    """从指定游标拉取一页动态并解析, 过滤直播推荐卡片.

    解析结果会写入进程内 ``_dynamic_cache``, 供后续按 ID 下载取图。
    每页条数由接口决定 (约 20 条), 页大小不由调用方指定。

    风控/限流时接口会返回空心响应 (无 ``items`` 且无 ``offset``), 与真实末页
    结构一致、无法单次区分; 本函数只如实上报 ``(records, next_offset, has_more)``,
    不在此判定抓完, 由有记忆的调用方 (如批量下载) 连续空页确认后自行停止。

    Args:
        uid (int): B 站用户 UID。
        offset (str): 翻页游标, 首页传空字符串。

    Returns:
        tuple[list[DynamicRecord], str, bool]: ``(本页动态, 下一页游标, 是否还有更多)``;
        游标为空串表示本页无后续游标。

    Callers:
        - ``services/online_sources/bilibili/source.py:search_session``
    """
    u = user.User(uid=uid)
    data = await _retry_coro(
        lambda: u.get_dynamics_new(offset), what="动态一页",
        is_transient=lambda exc: (
            isinstance(exc, ResponseCodeException) and exc.code in TRANSIENT_CODES
        ),
    )
    records: list[DynamicRecord] = []
    for item in data.get("items") or []:
        if item.get("type") in FILTER_TYPES:
            continue
        record = _parse_item(item)
        if record is not None:
            _dynamic_cache[record.id] = record
            records.append(record)
    next_offset = data.get("offset") or ""
    has_more = bool(data.get("has_more")) and bool(next_offset) and next_offset != offset
    return records, next_offset, has_more


async def resolve_record(dynamic_id: str) -> DynamicRecord:
    """按动态 ID 取解析后的动态记录 (优先进程内缓存).

    Args:
        dynamic_id (str): 动态 ID。

    Returns:
        DynamicRecord: 含发布时间 / 图片 / 视频信息的动态记录。

    Raises:
        ValueError: 动态无详情或解析失败。

    Callers:
        - ``services/online_sources/bilibili/source.py:BilibiliSource.fetch_meta``
    """
    record = _dynamic_cache.get(dynamic_id)
    if record is None:
        detail = await _desktop_detail(dynamic_id)
        if detail is None:
            raise ValueError(f"动态 {dynamic_id} 无可用详情")
        record = _parse_item(detail)
        if record is None:
            raise ValueError(f"动态 {dynamic_id} 解析失败")
        _dynamic_cache[dynamic_id] = record
    return record


async def fetch_video_record(query: str) -> VideoInfo:
    """免登录获取视频稿件信息 (标题 / 简介 / 发布时间 / 封面 / 画面分辨率).

    Args:
        query (str): 视频 BV 号 (如 ``BV1xx411c7mD``) 或 av 号 (如 ``av80433022``)。

    Returns:
        VideoInfo: 含 aid / desc / pub_ts / width / height 的视频稿件记录,
            宽高取自接口顶层 ``dimension`` (视频画面分辨率, 各分 P 可能
            不同; 接口未提供时为 None)。

    Raises:
        RuntimeError: 接口返回非 0 code。

    Callers:
        - ``services/online_sources/bilibili/source.py:BilibiliSource.fetch_meta``
        - ``services/online_sources/bilibili/source.py:BilibiliVideoSource._fill_video_dims``
        - ``services/online_sources/bilibili/source.py:BilibiliCommentSource.search_session``
        - ``services/online_sources/bilibili/client.py:resolve_comment``
    """
    key = query.strip()
    params = {"aid": int(key[2:])} if key.lower().startswith("av") else {"bvid": key}
    resp = await http_session().get(
        _VIDEO_VIEW_API,
        headers=_BILI_HEADERS,
        params=params,
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"code={data.get('code')} message={data.get('message')}")
    v = data["data"]
    dim = v.get("dimension") or {}
    return VideoInfo(
        aid=int(v["aid"]),
        bvid=v.get("bvid"),
        title=v.get("title"),
        cover=v.get("pic"),
        duration_text=None,
        play=None,
        desc=v.get("desc"),
        pub_ts=int(v["pubdate"]),
        width=dim.get("width"),
        height=dim.get("height"),
    )


def _parse_comment(
    rep: dict[str, Any], *, upper_mid: int | None, is_top: bool
) -> CommentRecord | None:
    """将一条评论条目解析为统一模型.

    评论图片 URL 统一升为 https (接口返回 http), 尺寸取图片条目自带的
    ``img_width`` / ``img_height``。评论作者与视频 UP 主相同者标记 ``is_up``。

    Args:
        rep (dict[str, Any]): 评论原始条目。
        upper_mid (int | None): 视频 UP 主 UID, 缺失时所有评论 ``is_up`` 为假。
        is_top (bool): 该评论是否来自接口的置顶评论列表。

    Returns:
        CommentRecord | None: 解析结果; 缺少 rpid 时返回 None。

    Callers:
        - ``services/online_sources/bilibili/client.py:fetch_video_comments``
    """
    rpid = str(rep.get("rpid_str") or rep.get("rpid") or "").strip()
    if not rpid:
        return None
    member = rep.get("member") or {}
    mid_raw = member.get("mid")
    author_mid = int(mid_raw) if mid_raw not in (None, "") else None
    content = rep.get("content") or {}
    pictures: list[ImageInfo] = []
    for pic in content.get("pictures") or []:
        url = _norm_url(pic.get("img_src"))
        if not url:
            continue
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        pictures.append(
            ImageInfo(url=url, width=pic.get("img_width"), height=pic.get("img_height"))
        )
    ctime = rep.get("ctime")
    return CommentRecord(
        id=rpid,
        author_mid=author_mid,
        author_name=member.get("uname"),
        pub_ts=int(ctime) if ctime is not None else None,
        text=re.sub(r"\s+", " ", content.get("message") or "").strip(),
        pictures=pictures,
        is_top=is_top,
        is_up=author_mid is not None and author_mid == upper_mid,
    )


async def fetch_video_comments(
    aid: int, *, offset: str = ""
) -> tuple[list[CommentRecord], str, bool]:
    """拉取一页视频主评论 (含置顶评论) 并解析.

    接口按热度返回主评论, 置顶评论单独列在 ``top_replies`` 与 ``top`` 的
    ``upper`` / ``admin`` 项; 合并后按 rpid 去重, 置顶标记写入
    ``CommentRecord.is_top``。分页游标取自
    ``cursor.pagination_reply.next_offset``, 为空表示没有后续页。
    解析结果写入进程内 ``_comment_cache``, 供元数据刷新按 rpid 定位。

    Args:
        aid (int): 视频 av 号。
        offset (str): 分页游标, 首页传空字符串。

    Returns:
        tuple[list[CommentRecord], str, bool]: ``(本页评论, 下一页游标, 是否还有更多)``。

    Raises:
        ResponseCodeException: 接口返回非 0 code (重试耗尽后)。

    Callers:
        - ``services/online_sources/bilibili/source.py:BilibiliCommentSource.search_session``
        - ``services/online_sources/bilibili/client.py:resolve_comment``
    """
    data = await _retry_coro(
        lambda: comment.get_comments_lazy(
            aid,
            CommentResourceType.VIDEO,
            offset=offset,
            order=OrderType.LIKE,
        ),
        what=f"视频 {aid} 评论",
        is_transient=lambda exc: (
            isinstance(exc, ResponseCodeException) and exc.code in TRANSIENT_CODES
        ),
    )
    upper = (data.get("upper") or {}).get("mid")
    upper_mid = int(upper) if upper not in (None, "") else None
    top_block = data.get("top") or {}
    top_replies = [*(data.get("top_replies") or [])]
    for key in ("upper", "admin"):
        rep = top_block.get(key)
        if isinstance(rep, dict) and (rep.get("rpid_str") or rep.get("rpid")):
            top_replies.append(rep)
    top_ids = {str(rep.get("rpid_str") or rep.get("rpid") or "") for rep in top_replies}
    records: list[CommentRecord] = []
    seen: set[str] = set()
    for rep in [*top_replies, *(data.get("replies") or [])]:
        rpid = str(rep.get("rpid_str") or rep.get("rpid") or "").strip()
        if not rpid or rpid in seen:
            continue
        record = _parse_comment(
            rep, upper_mid=upper_mid, is_top=rpid in top_ids
        )
        if record is None:
            continue
        seen.add(rpid)
        records.append(record)
        _comment_cache[rpid] = record
    cursor = data.get("cursor") or {}
    next_offset = (cursor.get("pagination_reply") or {}).get("next_offset") or ""
    has_more = bool(next_offset) and next_offset != offset
    return records, next_offset, has_more


async def resolve_comment(bvid: str, rpid: str) -> CommentRecord:
    """按视频与评论编号取解析后的评论记录 (优先进程内缓存).

    缓存未命中时按视频当前评论页顺序逐页扫描, 直到命中或没有后续页;
    扫描到的评论同时写入缓存, 由后续请求复用。

    Args:
        bvid (str): 视频 BV 号 (或 av 号)。
        rpid (str): 评论编号。

    Returns:
        CommentRecord: 含正文 / 作者 / 图片 / 置顶与 UP 主标记的评论记录。

    Raises:
        ValueError: 视频无有效 av 号, 或评论不存在。

    Callers:
        - ``services/online_sources/bilibili/source.py:BilibiliCommentSource.fetch_meta``
    """
    record = _comment_cache.get(rpid)
    if record is not None:
        return record
    video = await fetch_video_record(bvid)
    if video.aid is None:
        raise ValueError(f"视频 {bvid} 无有效 aid")
    offset = ""
    while True:
        records, next_offset, has_more = await fetch_video_comments(
            video.aid, offset=offset
        )
        for item in records:
            if item.id == rpid:
                return item
        if not has_more:
            raise ValueError(f"评论 {rpid} 不存在")
        offset = next_offset


async def fetch_bili_bytes(
    url: str, *, retries: int = 3, base_sleep: float = 1.5
) -> tuple[bytes, str]:
    """带 B 站 Referer 拉取图片字节与 Content-Type.

    供缩略图/大图代理与下载共用, 规避图床防盗链。B 站图床对大图传输存在
    间歇性连接中断, 故对网络异常按指数退避有限重试; 重试耗尽后仍会抛出
    最后一次异常, 不吞没错误。

    Args:
        url (str): B 站图床原图 URL。
        retries (int): 网络异常退避重试次数 (含首次), 默认 3。
        base_sleep (float): 首次退避秒数, 之后指数递增, 默认 1.5。

    Returns:
        tuple[bytes, str]: ``(字节内容, Content-Type)``。

    Raises:
        NetworkError: 网络或 HTTP 状态错误 (重试后仍失败)。

    Callers:
        - ``services/online_sources/bilibili/source.py:download``
    """
    last_exc: NetworkError | None = None
    for attempt in range(1, retries + 1):
        try:
            return await http_session().get_bytes(
                url, headers=_BILI_HEADERS, timeout=120.0,
            )
        except NetworkError as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(base_sleep * (2 ** (attempt - 1)))
    raise last_exc or NetworkError(f"图片拉取失败: {url}")
