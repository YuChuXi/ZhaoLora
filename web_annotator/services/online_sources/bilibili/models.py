"""B 站动态与视频评论数据模型.

与 ``bilibili_test/fetch_dynamics.py`` 采用同一套结构化模型, 供在线来源
(``services/online_sources/bilibili/source.py``) 解析动态与评论, 并将每张图
映射为一张卡片.

Callers:
    - ``services/online_sources/bilibili/client.py:`` 模块
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class Author(BaseModel):
    """动态/图文作者信息.

    Args:
        mid (int | None): 作者 UID。
        name (str | None): 作者昵称。
        pub_ts (int | str | None): 发布时间戳 (desktop 接口为 int, v1 接口为字符串)。
    """

    mid: int | None
    name: str | None
    pub_ts: int | str | None


class ImageInfo(BaseModel):
    """图片原图信息.

    Args:
        url (str): 原图 URL (无 ``@`` 缩略图后缀)。
        width (int | None): 图片宽度。
        height (int | None): 图片高度。
    """

    url: str
    width: int | None
    height: int | None


class TopicInfo(BaseModel):
    """话题信息.

    Args:
        id (int | str | None): 话题 ID。
        name (str): 话题名称。
        jump_url (str | None): 话题跳转链接。
    """

    id: int | str | None
    name: str
    jump_url: str | None


class VideoInfo(BaseModel):
    """视频稿件信息.

    动态接口仅提供 bvid/title/cover/duration_text/play; 视频信息接口
    (``client.fetch_video_record``) 另有 aid/desc/pub_ts/width/height, 均可选。

    Args:
        aid (int | None): 视频 av 号 (仅视频信息接口)。
        bvid (str | None): 视频 BV 号。
        title (str | None): 视频标题。
        cover (str | None): 视频封面 URL。
        duration_text (str | None): 视频时长文本。
        play (str | None): 播放量。
        desc (str | None): 视频简介 (仅视频信息接口)。
        pub_ts (int | None): 发布时间 Unix 秒 (仅视频信息接口)。
        width (int | None): 视频画面宽 (仅视频信息接口 dimension)。
        height (int | None): 视频画面高 (仅视频信息接口 dimension)。
    """

    aid: int | None = None
    bvid: str | None
    title: str | None
    cover: str | None
    duration_text: str | None
    play: str | None
    desc: str | None = None
    pub_ts: int | None = None
    width: int | None = None
    height: int | None = None


class StatInfo(BaseModel):
    """动态统计信息.

    Args:
        like (int | None): 点赞数。
        comment (int | None): 评论数。
        forward (int | None): 转发数。
    """

    like: int | None
    comment: int | None
    forward: int | None


class DynamicRecord(BaseModel):
    """一条动态或图文 (opus) 记录, 转发动态递归挂载于 ``forwarded``。

    Args:
        id (str): 动态 ID。
        type (str | None): 动态类型 (如 ``DYNAMIC_TYPE_DRAW``)。
        author (Author | None): 作者信息。
        pub_ts (int | str | None): 发布时间戳。
        text (str): 正文文本。
        topic (TopicInfo | None): 话题。
        images (list[ImageInfo]): 图片原图列表。
        video (VideoInfo | None): 视频稿件信息, 非视频动态为 None。
        stat (StatInfo | None): 点赞/评论/转发统计。
        forwarded (DynamicRecord | None): 转发动态的原始记录。
    """

    id: str
    type: str | None
    author: Author | None
    pub_ts: int | str | None
    text: str
    topic: TopicInfo | None
    images: list[ImageInfo]
    video: VideoInfo | None
    stat: StatInfo | None
    forwarded: DynamicRecord | None = None


class SessionState(BaseModel):
    """B 站搜索会话的续拉状态.

    Attributes:
        offsets (list[str]): 动态拉取 offset 栈, 栈顶为当前游标, 空串表示从头开始.
    """

    offsets: list[str] = Field(default_factory=lambda: [""])


class CommentRecord(BaseModel):
    """视频评论区的一条主评论.

    Args:
        id (str): 评论 rpid (评论编号)。
        author_mid (int | None): 评论作者 UID。
        author_name (str | None): 评论作者昵称。
        pub_ts (int | None): 评论发布时间 Unix 秒。
        text (str): 评论正文 (空白折叠为单空格)。
        pictures (list[ImageInfo]): 评论携带的图片原图列表。
        is_top (bool): 是否为该视频的置顶评论。
        is_up (bool): 是否为视频 UP 主发布的评论。
    """

    id: str
    author_mid: int | None
    author_name: str | None
    pub_ts: int | None
    text: str
    pictures: list[ImageInfo]
    is_top: bool = False
    is_up: bool = False


class CommentSessionState(BaseModel):
    """视频评论图片源的续拉状态.

    Attributes:
        offset (str): 评论分页游标, 空串表示从第一页开始。
        aid (int): 视频 av 号, 首次搜索解析后缓存, 供续拉复用。
        bvid (str): 视频 BV 号, 用作帖子 id 前缀与文件名。
    """

    offset: str = ""
    aid: int = 0
    bvid: str = ""


