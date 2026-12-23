"""生成训练用配置文本, 并按子目录统计蒙版状态.

各导出格式的配置文本由 ``assets/configs/<格式名>/<变体名>/`` 下的 Jinja2 模板渲染: 顶层
模板目录名即格式名, 其下子目录名即变体名, 变体目录内 ``*.j2`` 去掉后缀即该变体的配置文件
名; 每个模板需要哪些变量由其自身声明决定(``jinja2.meta.find_undeclared_variables`` 解析其
语法树), 再从 ``_VARIABLES`` 按变量名取数据。因此新增格式或变体只需在 ``assets/configs/``
新建模板, 并在 ``.env`` 中按 ``<格式大写下划线>_CONFIG_ROOT`` 约定命名位置变量, 本模块
无需登记任何格式、变体、模板或环境变量的对应关系。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import jinja2
from jinja2.meta import find_undeclared_variables
from jinja2.sandbox import ImmutableSandboxedEnvironment

from services.core.natural import natural_key
from services.state.mask import has_mask
from services.models import (
    LoraMode,
    MaskStats,
    ReadySubset,
    ReadyTomlResult,
    WorkDirInfo,
)
from services.core.storage import NON_BROWSABLE_DIRS, VIDEO_DIRNAME
from services.dataset.captions import load_captions
from services.dataset.runtime import Dataset
from services.dataset.workdir import WorkDir, count_images
from services.tagging.clean import tag_key
from services.tagging.stats import count_tags


# ---- 模板渲染(assets/ 下的 Jinja2 文件) ----

# 配置模板的渲染环境:
# - 沙箱: 模板只能访问传入的变量与只读能力, 无法经属性链逃逸到 os/filesystem(默认
#   ``Environment`` 可经 ``cycler.__init__.__globals__`` 之类读到任意对象, 而声明式变量
#   检查对这类载荷无效), 也不能就地修改传入的字典;
# - ``StrictUndefined``: 取用未提供的变量(或字典不存在的键)直接失败, 不静默渲染成空串;
# - 关闭自动转义(TOML 为纯文本); trim/lstrip_blocks 使独占一行的控制标签不产生空行
_JINJA_ENV = ImmutableSandboxedEnvironment(
    loader=jinja2.FileSystemLoader(Path(__file__).resolve().parent.parent / "assets"),
    undefined=jinja2.StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)

# web_annotator 应用根目录(server.py 所在目录), 用于把相对的路径类环境变量锚定到项目内
_APP_DIR = Path(__file__).resolve().parents[1]

# 各格式模板所在目录(``assets/configs/``); 其下每个子目录即一种配置导出格式
_TEMPLATE_ROOT = Path(__file__).resolve().parent.parent / "assets" / "configs"

# 各格式的模板清单: 格式名(顶层模板目录名) → 变体名(子目录名) → {配置文件名: 模板相对路径}.
# 预览键、导出请求键校验与前端标签页均以配置文件名集合为准, 故新增模板文件即自动生效,
# 代码不登记文件名单; 不含 ``*.j2`` 文件的变体子目录不收录
TRAIN_FORMAT_TEMPLATES: dict[str, dict[str, dict[str, str]]] = {
    fmt.name: {
        variant.name: {
            p.stem: f"configs/{fmt.name}/{variant.name}/{p.name}"
            for p in sorted(variant.glob("*.j2"))
        }
        for variant in sorted(fmt.iterdir())
        if variant.is_dir() and any(variant.glob("*.j2"))
    }
    for fmt in sorted(_TEMPLATE_ROOT.iterdir())
    if fmt.is_dir()
}


def _env_root(key: str) -> Path:
    """读取指向根目录的环境变量并解析为绝对路径.

    相对路径按应用根目录 ``web_annotator/`` 锚定.

    Args:
        key (str): 环境变量名.

    Returns:
        Path: 解析后的绝对根目录.

    Raises:
        ValueError: 变量未配置或值为空.

    Callers:
        - ``services/ready.py:export_dir``
        - ``services/ready.py:output_dir``
    """
    value = os.environ.get(key, "").strip()
    if not value:
        raise ValueError(f"未配置 {key}(见 .env.example)")
    path = Path(value).expanduser()
    return path if path.is_absolute() else (_APP_DIR / path).resolve()


def _format_env_key(train_format: str, kind: str) -> str:
    """按格式名推导该格式的位置类环境变量名 ``<格式大写下划线>_<kind>``.

    格式名即 ``assets/configs/`` 下的模板目录名, 故新增格式只需新建模板目录并在 ``.env``
    中按同一约定命名变量(见 .env.example), 本模块不登记格式与环境变量的对应关系.

    Args:
        train_format (str): 配置导出格式, 即顶层模板目录名.
        kind (str): 变量用途后缀, 如 ``CONFIG_ROOT`` / ``OUTPUT_ROOT``.

    Returns:
        str: 环境变量名.

    Callers:
        - ``services/ready.py:export_dir``
        - ``services/ready.py:output_dir``
    """
    return f"{train_format.upper().replace('-', '_')}_{kind}"


def export_dir(root_name: str, train_format: str, variant: str) -> Path:
    """返回该格式该变体的配置导出目录 ``{格式对应配置根}/{数据集名}-{变体}``.

    配置根取 ``{格式名}_CONFIG_ROOT`` 环境变量; 目录名由数据集名与变体名拼接, 使同一数据
    集的不同变体导出到互不覆盖的目录。渲染配置与导出写入共用本函数, 保证文本内的路径与
    真实写入位置一致.

    Args:
        root_name (str): 数据集名, 与变体名拼接后作为导出目录名.
        train_format (str): 配置导出格式, 即顶层模板目录名.
        variant (str): 配置变体, 即格式模板目录下的子目录名.

    Returns:
        Path: 配置导出目录的绝对路径.

    Raises:
        ValueError: 对应配置根环境变量未配置.

    Callers:
        - ``services/ready.py:_config_dir``
        - ``routes/ready.py:export``
    """
    return _env_root(_format_env_key(train_format, "CONFIG_ROOT")) / f"{root_name}-{variant}"


def output_dir(root_name: str, train_format: str, variant: str) -> Path:
    """返回该格式该变体的训练产物目录 ``{格式对应产物根}/{数据集名}-{变体}``.

    产物根取 ``{格式名}_OUTPUT_ROOT`` 环境变量。目录按数据集名与变体名拼接后分列, 避免不同
    数据集或同一数据集的不同变体在同一产物根下用相同的 epoch/step 子目录名互相覆盖。仅声明
    ``output_dir`` 变量的模板会取用本函数, 以相对工作目录写产物的模板不受影响。

    Args:
        root_name (str): 数据集名, 与变体名拼接后作为产物目录名.
        train_format (str): 配置导出格式, 即顶层模板目录名.
        variant (str): 配置变体, 即格式模板目录下的子目录名.

    Returns:
        Path: 训练产物目录的绝对路径.

    Raises:
        ValueError: 对应产物根环境变量未配置.

    Callers:
        - ``services/ready.py:_artifact_dir``
    """
    return _env_root(_format_env_key(train_format, "OUTPUT_ROOT")) / f"{root_name}-{variant}"


def reg_candidates() -> list[WorkDirInfo]:
    """扫描环境变量 ``REG_ROOT`` 下的子目录, 返回可选的正则化数据目录.

    候选口径与数据集工作目录一致: 跳过隐藏目录、非浏览目录与视频目录, 只保留含图片的
    一级子目录. ``REG_ROOT`` 未配置时返回空列表, 页面因此不显示正则化候选;
    「正则化」开启但候选为空时由 ``_reg_dirs`` 报错, 不静默生成空数据段.

    Args:
        None: 无入参.

    Returns:
        list[WorkDirInfo]: 按名称自然序排列的候选目录摘要(名称与图片数).

    Callers:
        - ``routes/ready.py:dirs``
        - ``services/ready.py:_reg_dirs``
    """
    if not os.environ.get("REG_ROOT", "").strip():
        return []
    root = _env_root("REG_ROOT")
    candidates: list[WorkDirInfo] = []
    for path in sorted(root.iterdir(), key=lambda p: natural_key(p.name)):
        if (
            not path.is_dir()
            or path.name.startswith(".")
            or path.name in NON_BROWSABLE_DIRS
            or path.name == VIDEO_DIRNAME
        ):
            continue
        count = count_images(path)
        if count:
            candidates.append(WorkDirInfo(name=path.name, label=path.name, image_count=count))
    return candidates


def _selected(dataset: Dataset, dirs: list[str] | None) -> list[WorkDir]:
    """按 ``main`` 优先 + 自然序挑出参与导出的工作目录.

    Args:
        dataset (Dataset): 当前数据集.
        dirs (list[str] | None): 参与导出的目录名; None 表示全部.

    Returns:
        list[WorkDir]: 命中的工作目录; 目录名不在数据集中时跳过.

    Callers:
        - ``services/ready.py:exportable_dirs``
        - ``services/ready.py:_build_plan``
    """
    work_dirs = dataset.work_dirs()
    if dirs is None:
        return work_dirs
    available = {w.name: w for w in work_dirs}
    ordered = ["main"] if "main" in dirs else []
    ordered.extend(sorted((n for n in dirs if n != "main" and n in available), key=natural_key))
    return [available[n] for n in ordered]


def exportable_dirs(dataset: Dataset, dirs: list[str] | None = None) -> list[str]:
    """返回参与导出且有图片的工作目录名(``main`` 优先, 其余按自然序).

    Args:
        dataset (Dataset): 当前数据集.
        dirs (list[str] | None): 参与导出的工作目录名; None 表示全部.

    Returns:
        list[str]: 目录名列表; 无可导出目录时为空.

    Callers:
        - ``routes/ready.py:export``
    """
    return [w.name for w in _selected(dataset, dirs)]


def subdir_mask_stats(dataset: Dataset, work: WorkDir) -> MaskStats:
    """统计一个工作目录的就绪状态: 图片 / 标注 / 描述 / 蒙版计数与就绪判定.

    标注与蒙版均按图片逐张判定, 仅统计有对应图片的条目;
    描述计数取该目录 ``captions.json`` 中有条目的图片数;
    整体 mask_status: 全部有蒙版 →「完整」；否则 →「无」;
    ready: 标注全部存在, 且蒙版全部存在或全无.

    Args:
        dataset (Dataset): 当前数据集.
        work (WorkDir): 待统计的工作目录.

    Returns:
        MaskStats: 含 main_count / text_count / caption_count / mask_complete /
            mask_none / ready 的统计.

    Callers:
        - ``routes/ready.py:dirs``
        - ``services/ready.py:_build_plan``
    """
    images = work.images()
    captions = load_captions(work.dataset.storage.captions_file(work.path)) if images else {}
    complete = 0
    none = 0
    text_count = 0
    caption_count = 0
    for img in images:
        if any(s.suffix == ".txt" for s in img.siblings):
            text_count += 1
        if captions.get(img.abs.name):
            caption_count += 1
        if has_mask(dataset.mask_dir, img.rel):
            complete += 1
        else:
            none += 1
    total = complete + none
    status = "完整" if total > 0 and none == 0 else "无"
    return MaskStats(
        name=work.name,
        mask_status=status,
        main_count=total,
        text_count=text_count,
        caption_count=caption_count,
        mask_complete=complete,
        mask_none=none,
        ready=total > 0 and text_count == total and (complete == total or complete == 0),
    )


def _alloc_repeats(res_list: list[int | None], total_repeats: int) -> list[int]:
    """把子集级总重复次数均分到该子集的各分辨率块.

    均分规则: base = floor(total_repeats / 块数), remainder 个 +1,
    优先分配给最靠近 1024 的分辨率(同距则高分辨率优先).

    Args:
        res_list (list[int | None]): 该子集的分辨率列表, None 表示不带 resolution 行的块.
        total_repeats (int): 子集级总重复次数, 须 >= len(res_list).

    Returns:
        list[int]: 各分辨率块的 num_repeats(按 res_list 顺序), 每项 >= 1.

    Callers:
        - ``services/ready.py:_build_plan``
    """
    n = len(res_list)
    base, remainder = divmod(total_repeats, n)

    def _priority(i: int) -> tuple[int, int]:
        """分辨率块 i 的 +1 优先级: (距 1024 的绝对差, 负分辨率), 越小越优先.

        Args:
            i (int): 分辨率块索引.

        Returns:
            tuple[int, int]: ``(距 1024 的绝对差, 负分辨率)``; 无分辨率时为 ``(0, 0)``.
        """
        r = res_list[i]
        return (abs(r - 1024), -r) if r is not None else (0, 0)

    reps = [base] * n
    for i in sorted(range(n), key=_priority)[:remainder]:
        reps[i] += 1
    return reps


def _top_caption_tags(works: list[WorkDir], trigger_word: str) -> list[str]:
    """统计参与导出子集标注文件中出现次数最多的标签(按样本去重计数).

    标签解析与归一化口径与标签统计页一致(``count_tags``), 触发词自身从结果中
    排除以免与单独写入的触发词重复.

    Args:
        works (list[WorkDir]): 参与导出的工作目录.
        trigger_word (str): 该数据集触发词, 用于排除自身.

    Returns:
        list[str]: 出现次数最多的标签, 最多 10 个, 按频率降序.

    Callers:
        - ``services/ready.py:_prompt_head``
    """
    result = count_tags([w.path for w in works], per_sample=True)
    trigger_key = tag_key(trigger_word) if trigger_word else None
    return [
        r.tag for r in result.tags
        if trigger_key is None or tag_key(r.tag) != trigger_key
    ][:10]


# ---- 目录计划: 参与导出的目录及其分辨率与重复次数(与配置格式无关) ----

@dataclass(frozen=True)
class _DirPlan:
    """单个工作目录的导出计划.

    Attributes:
        stats (MaskStats): 该目录的图片/标注/蒙版计数与就绪状态.
        image_dir (str): 图片目录绝对路径.
        mask_dir (str | None): 蒙版目录绝对路径; 蒙版状态非「完整」时为 None.
        image_count (int): 图片数.
        resolutions (list[int | None]): 该目录的分辨率列表; None 表示不带分辨率.
        repeats (list[int]): 与 ``resolutions`` 一一对应的 num_repeats.
    """

    stats: MaskStats
    image_dir: str
    mask_dir: str | None
    image_count: int
    resolutions: list[int | None]
    repeats: list[int]

    @property
    def name(self) -> str:
        """目录名.

        Returns:
            str: 目录名(即 ``stats.name``).
        """
        return self.stats.name


@dataclass(frozen=True)
class _RegDir:
    """单个正则化目录的选择结果.

    Attributes:
        name (str): 目录名.
        image_dir (str): 图片目录绝对路径.
        image_count (int): 图片数.
        resolutions (list[int | None]): 该目录的分辨率列表; None 表示不带分辨率.
    """

    name: str
    image_dir: str
    image_count: int
    resolutions: list[int | None]


def _reg_dirs(ctx: "_ExportContext") -> list[_RegDir]:
    """按本次勾选装配正则化目录, 每个目录的 num_repeats 固定为 1.

    ``ctx.reg_dirs`` 为 None 时取 ``REG_ROOT`` 下全部候选, 空列表表示不附加正则化数据;
    勾选名称必须存在于候选中, 否则报错而不静默丢弃.

    Args:
        ctx (_ExportContext): 本次生成的输入.

    Returns:
        list[_RegDir]: 选中的正则化目录(按名称自然序).

    Raises:
        ValueError: 已开启正则化但候选为空, 或勾选的目录名不在候选中.

    Callers:
        - ``services/ready.py:_ExportContext.reg_plan``
    """
    if not ctx.use_reg:
        return []
    candidates = {c.name: c for c in reg_candidates()}
    if not candidates:
        raise ValueError(
            "已开启「正则化」但 REG_ROOT 未配置或无含图片的子目录(见 .env.example); 或关闭该开关"
        )
    names = sorted(candidates if ctx.reg_dirs is None else ctx.reg_dirs, key=natural_key)
    unknown = [name for name in names if name not in candidates]
    if unknown:
        raise ValueError(f"正则化目录不存在: {', '.join(unknown)}")
    root = _env_root("REG_ROOT")
    return [
        _RegDir(
            name=name,
            image_dir=str((root / name).resolve()),
            image_count=candidates[name].image_count,
            resolutions=list(dict.fromkeys(
                r for r in ctx.reg_resolutions.get(name, []) if isinstance(r, int) and r > 0
            )) or [None],
        )
        for name in names
    ]


def _build_plan(ctx: "_ExportContext") -> list[_DirPlan]:
    """构造函数无关的目录计划: 每个参与导出的目录一项.

    子集级总重复次数取 ``max(该目录分辨率块数, ceil(target_images / 参与导出目录图片总数))``
    (参与导出图片总数为 0 时取块数)以保证每个分辨率块 num_repeats >= 1, 再经
    ``_alloc_repeats`` 均分到各分辨率块。分辨率取侧栏输入(去重、去非法值); 留空时该目录
    只有一个不分块的条目, 渲染方式由模板决定(省略 resolution 键, 或按模板内的默认分辨率
    训练)。

    Args:
        ctx (_ExportContext): 本次生成的输入.

    Returns:
        list[_DirPlan]: 各目录的导出计划(不含正则化数据集).

    Callers:
        - ``services/ready.py:_ExportContext.plan``
    """
    selected = _selected(ctx.dataset, ctx.dirs)
    total = sum(len(w.image_files()) for w in selected)
    per_target = -(-ctx.target_images // total) if total else 1

    plan: list[_DirPlan] = []
    for work in selected:
        # 目录内同一分辨率只保留首个, 重复值无独立语义
        resolutions: list[int | None] = list(dict.fromkeys(
            r for r in ctx.subset_resolutions.get(work.name, [])
            if isinstance(r, int) and r > 0
        )) or [None]
        stats = subdir_mask_stats(ctx.dataset, work)
        plan.append(_DirPlan(
            stats=stats,
            image_dir=str(work.path.resolve()),
            mask_dir=str((ctx.dataset.mask_dir / work.name).resolve())
            if stats.mask_status == "完整" else None,
            image_count=len(work.image_files()),
            resolutions=resolutions,
            repeats=_alloc_repeats(resolutions, max(len(resolutions), per_target)),
        ))
    return plan


@dataclass
class _ExportContext:
    """单次配置生成的输入与派生数据(模板变量取值的唯一来源).

    Attributes:
        dataset (Dataset): 当前数据集.
        mode (LoraMode): 训练模式.
        train_format (str): 配置导出格式(即顶层模板目录名).
        variant (str): 配置变体(即格式模板目录下的子目录名).
        dirs (list[str] | None): 参与导出的工作目录名; None 表示全部.
        target_images (int): 目标图片数.
        train_steps (int): 训练步数, 供模板按其内定义的比例推导预热与保存间隔.
        subset_resolutions (dict[str, list[int]]): 目录名→分辨率列表.
        use_reg (bool): 是否附带正则化数据段.
        trigger_word (str): 数据集触发词.
        reg_dirs (list[str] | None): 参与导出的正则化目录名; None 表示 REG_ROOT 下全部候选.
        reg_resolutions (dict[str, list[int]]): 正则化目录名→分辨率列表.
    """

    dataset: Dataset
    mode: LoraMode
    train_format: str
    variant: str
    dirs: list[str] | None
    target_images: int
    train_steps: int
    subset_resolutions: dict[str, list[int]]
    use_reg: bool
    trigger_word: str
    reg_dirs: list[str] | None
    reg_resolutions: dict[str, list[int]]
    _work_dirs: list[WorkDir] | None = field(default=None, repr=False)
    _plan: list[_DirPlan] | None = field(default=None, repr=False)
    _reg: list[_RegDir] | None = field(default=None, repr=False)

    def work_dirs(self) -> list[WorkDir]:
        """数据集内含图片的工作目录(``main`` 置顶).

        Returns:
            list[WorkDir]: 工作目录列表.

        Callers:
            - ``services/ready.py:_prompt_head``
            - ``services/ready.py:build_ready``
        """
        if self._work_dirs is None:
            self._work_dirs = self.dataset.work_dirs()
        return self._work_dirs

    def plan(self) -> list[_DirPlan]:
        """本格式的目录计划(参与导出的目录及其分辨率与 num_repeats), 记忆化.

        Returns:
            list[_DirPlan]: 目录计划.

        Callers:
            - ``services/ready.py:_group_datasets``
            - ``services/ready.py:_directory_entries``
            - ``services/ready.py:build_ready``
        """
        if self._plan is None:
            self._plan = _build_plan(self)
        return self._plan

    def reg_plan(self) -> list[_RegDir]:
        """本次选择的正则化目录计划, 记忆化.

        Returns:
            list[_RegDir]: 选中的正则化目录; 未开启正则化时为空列表.

        Callers:
            - ``services/ready.py:_group_datasets``
            - ``services/ready.py:_directory_entries``
            - ``services/ready.py:build_ready``
        """
        if self._reg is None:
            self._reg = _reg_dirs(self)
        return self._reg


# 模板变量: 变量名 → 取值函数(模板声明需要哪些变量, 渲染时就取哪些)


def _group_datasets(ctx: _ExportContext) -> list[dict]:
    """装配 ``groups`` 变量: 数据块及其中的子集.

    以 (分辨率, 是否携带蒙版目录) 为键分组, 每组一个数据块: 分辨率按首次出现顺序, 同一
    分辨率下携带蒙版目录的子集自成一类 —— 部分训练框架仅当块内全部子集都携带
    conditioning 目录时才按蒙版数据集校验, 两类不得混入同一块; 不带分辨率的子集归入
    不带分辨率行的块. ``use_reg`` 为真时追加正则化数据(caption 为类提示词, num_repeats
    固定 1).

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        list[dict]: 每项 ``{"resolution": int | None, "subsets": [...]}``.

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    blocks: dict[tuple[int | None, bool], list[dict]] = {}
    for entry in ctx.plan():
        for resolution, repeats in zip(entry.resolutions, entry.repeats):
            blocks.setdefault((resolution, entry.mask_dir is not None), []).append({
                "image_dir": entry.image_dir,
                "conditioning_data_dir": entry.mask_dir,
                "repeats": repeats,
            })

    order: dict[int | None, int] = {}
    for key in blocks:
        order.setdefault(key[0], len(order))
    groups = [
        {"resolution": key[0], "subsets": blocks[key]}
        for key in sorted(blocks, key=lambda k: (order[k[0]], not k[1]))
    ]
    if ctx.use_reg:
        for entry in ctx.reg_plan():
            for resolution in entry.resolutions:
                groups.append({
                    "resolution": resolution,
                    "subsets": [{
                        "image_dir": entry.image_dir,
                        "conditioning_data_dir": None,
                        "repeats": 1,
                    }],
                })
    return groups


def _directory_entries(ctx: _ExportContext) -> list[dict]:
    """装配 ``directories`` 变量: 每个目录一项及其逐分辨率重复次数.

    仅装配数据 —— 每个参与导出的目录给出 ``path`` / ``mask_path`` /
    ``resolution_repeats``(逐分辨率的 num_repeats); 归并成目录块的规则(按 num_repeats
    分组, 同值的分辨率合并进该块的 resolutions 列表, 某目录在不同分辨率上取值不同时
    输出多个同 path 块)由模板决定。``use_reg`` 为真时追加正则化目录(num_repeats 固定 1),
    reg 图以类提示词 caption 参与同一损失计算, 效果即先验保持。

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        list[dict]: 每项 ``{"path": str, "mask_path": str | None, "resolution_repeats": [...]}``.

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    directories = [
        {
            "path": entry.image_dir,
            "mask_path": entry.mask_dir,
            "resolution_repeats": [
                {"resolution": resolution, "repeats": repeats}
                for resolution, repeats in zip(entry.resolutions, entry.repeats)
            ],
        }
        for entry in ctx.plan()
    ]
    if ctx.use_reg:
        for entry in ctx.reg_plan():
            directories.append({
                "path": entry.image_dir,
                "mask_path": None,
                "resolution_repeats": [
                    {"resolution": resolution, "repeats": 1}
                    for resolution in entry.resolutions
                ],
            })
    return directories


def _training_mode(ctx: _ExportContext) -> str:
    """装配 ``mode`` 变量: 本次请求的训练模式(画风 / 角色).

    只透传模式名, 各模式对应什么超参(如网络 rank)由模板自行决定.

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        str: 模式名(``style`` / ``character``).

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    return ctx.mode


def _train_steps(ctx: _ExportContext) -> int:
    """装配 ``train_steps`` 变量: 本次请求指定的训练步数.

    只透传步数, 预热与保存间隔由模板按其内定义的比例自行推导.

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        int: 训练步数.

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    return ctx.train_steps


def _comfyui_models_root(ctx: _ExportContext) -> str:
    """装配 ``comfyui_models_root`` 变量: ComfyUI 模型根目录的绝对路径.

    取环境变量 ``COMFYUI_MODELS_ROOT``(见 .env.example), 供模板拼接各权重文件路径
    (``{{ comfyui_models_root }}/diffusion_models/...``), 使模型根目录迁移只需改 `.env`.

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据(未使用).

    Returns:
        str: 模型根目录的绝对路径.

    Raises:
        ValueError: 环境变量未配置.

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    return str(_env_root("COMFYUI_MODELS_ROOT"))


def _prompt_head(ctx: _ExportContext) -> str:
    """装配 ``head`` 变量: 采样提示词的起始段.

    触发词(可为空) + 参与导出目录中出现次数最多的标签(最多 10 个)拼接而成.

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        str: 以 ``", "`` 分隔的标签串; 无内容时为空串.

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    works = _selected(ctx.dataset, ctx.dirs)
    top = _top_caption_tags(works, ctx.trigger_word)
    return ", ".join(t for t in [ctx.trigger_word, *top] if t)


def _dataset_name(ctx: _ExportContext) -> str:
    """装配 ``root_name`` 变量: 数据集名, 供模板派生文件名与运行名.

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        str: 数据集名(数据集根目录名).

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    return ctx.dataset.name


def _config_dir(ctx: _ExportContext) -> str:
    """装配 ``export_dir`` 变量: 本格式该变体配置导出的绝对目录.

    供模板引用同目录下的兄弟配置文件(如 ``{{ export_dir }}/dataset.toml``).

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        str: 配置导出目录的绝对路径.

    Raises:
        ValueError: 本格式的配置根环境变量未配置.

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    return str(export_dir(ctx.dataset.name, ctx.train_format, ctx.variant))


def _artifact_dir(ctx: _ExportContext) -> str:
    """装配 ``output_dir`` 变量: 本格式该变体训练产物的绝对目录.

    仅声明该变量的模板会取用, 因此未配置产物根环境变量的格式不受影响.

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        str: 训练产物目录的绝对路径.

    Raises:
        ValueError: 本格式的产物根环境变量未配置.

    Callers:
        - ``services/ready.py:_render_files`` (经 ``_VARIABLES`` 按变量名调用)
    """
    return str(output_dir(ctx.dataset.name, ctx.train_format, ctx.variant))


_VARIABLES: dict[str, Callable[[_ExportContext], object]] = {
    "groups": _group_datasets,
    "directories": _directory_entries,
    "mode": _training_mode,
    "train_steps": _train_steps,
    "head": _prompt_head,
    "root_name": _dataset_name,
    "export_dir": _config_dir,
    "output_dir": _artifact_dir,
    "comfyui_models_root": _comfyui_models_root,
}


def _declared_variables(template_path: str) -> set[str]:
    """解析模板语法树, 得到其声明使用且未在模板内部定义的变量名集合.

    Args:
        template_path (str): 模板相对 ``assets/`` 的路径, 如 ``configs/<格式>/<变体>/lora.toml.j2``.

    Returns:
        set[str]: 变量名集合.

    Callers:
        - ``services/ready.py:_render_files``
    """
    source = _JINJA_ENV.loader.get_source(_JINJA_ENV, template_path)[0]
    return find_undeclared_variables(_JINJA_ENV.parse(source))


def _render_files(ctx: _ExportContext) -> dict[str, str]:
    """渲染该格式与变体模板目录下的全部模板.

    每个模板需要哪些变量由其自身声明决定, 再按 ``_VARIABLES`` 取对应数据, 故新增模板
    文件即自动纳入渲染, 本模块不登记模板名单; 渲染结果即导出写入的文本(导出不再改写
    任何字段).

    Args:
        ctx (_ExportContext): 本次生成的输入与派生数据.

    Returns:
        dict[str, str]: 配置文件名 → 配置文本.

    Raises:
        ValueError: 模板声明了 ``_VARIABLES`` 中未登记的变量.

    Callers:
        - ``services/ready.py:build_ready``
    """
    files: dict[str, str] = {}
    for name, path in TRAIN_FORMAT_TEMPLATES[ctx.train_format][ctx.variant].items():
        needed = _declared_variables(path)
        unknown = needed - _VARIABLES.keys()
        if unknown:
            raise ValueError(
                f"{path} 声明了未登记的变量 {sorted(unknown)}; "
                "请在 services/ready.py:_VARIABLES 中补充取值函数"
            )
        files[name] = _JINJA_ENV.get_template(path).render(
            **{variable: _VARIABLES[variable](ctx) for variable in sorted(needed)}
        )
    return files


def build_ready(
    dataset: Dataset,
    *,
    mode: LoraMode,
    train_format: str,
    variant: str,
    dirs: list[str] | None = None,
    target_images: int = 512,
    train_steps: int = 500,
    subset_resolutions: dict[str, list[int]] | None = None,
    use_reg: bool = True,
    reg_dirs: list[str] | None = None,
    reg_resolutions: dict[str, list[int]] | None = None,
    trigger_word: str = "",
) -> ReadyTomlResult:
    """生成指定格式的整套训练配置文本, 并汇总子集与蒙版统计.

    ``dirs`` 指定参与导出的工作目录名列表; 为 None 时表示全部目录, 为空列表时表示一个
    目录都不导出(返回空 subsets)。配置文件集合与文本内容完全由
    ``assets/configs/<格式>/<变体>`` 下的模板决定, 渲染时即按 ``export_dir`` 写出引用同目录
    文件的绝对路径, 因此预览文本与导出写入的文本一致, 导出不再改写任何字段。

    某目录蒙版状态为「完整」时, 「是否携带蒙版目录」在配置中体现为: 数据块按
    (分辨率, 是否携带) 分组以免两类子集混入同一块, 目录项则带 ``mask_path``。

    Args:
        dataset (Dataset): 当前数据集.
        mode (LoraMode): 训练模式, 决定网络 rank(画风 style=16, 角色 character=32).
        train_format (str): 配置导出格式(即顶层模板目录名).
        variant (str): 配置变体(即格式模板目录下的子目录名).
        dirs (list[str] | None): 参与导出的工作目录名; None 表示全部, 空列表表示不导出.
        target_images (int): 目标图片数, 据此计算各目录的 num_repeats.
        train_steps (int): 训练步数; 预热与保存间隔由模板按步数比例推导.
        subset_resolutions (dict[str, list[int]] | None): 目录名→分辨率列表; 留空按该格式
            的兜底规则处理.
        use_reg (bool): 是否附带正则化数据段(各格式模板均按其结构渲染).
        reg_dirs (list[str] | None): 参与导出的正则化目录名; None 表示 ``REG_ROOT`` 下
            全部候选, 空列表表示不附加正则化数据.
        reg_resolutions (dict[str, list[int]] | None): 正则化目录名→分辨率列表; 留空时
            对应目录不带 resolution.
        trigger_word (str): 该数据集触发词, 供模板写入采样提示词; 可为空.

    Returns:
        ReadyTomlResult: 含 files(文件名→配置文本)、subsets、subset_repeats、reg_subsets.

    Raises:
        ValueError: 本格式的位置类环境变量未配置, 模板变量未登记, 或正则化目录选择无效.

    Callers:
        - ``routes/ready.py:toml``
    """
    ctx = _ExportContext(
        dataset=dataset,
        mode=mode,
        train_format=train_format,
        variant=variant,
        dirs=dirs,
        target_images=target_images,
        train_steps=train_steps,
        subset_resolutions=subset_resolutions or {},
        use_reg=use_reg,
        reg_dirs=reg_dirs,
        reg_resolutions=reg_resolutions or {},
        trigger_word=trigger_word,
    )
    files = _render_files(ctx)
    plan = ctx.plan()
    subsets = [
        ReadySubset(
            name=entry.name,
            image_dir=entry.image_dir,
            image_count=entry.image_count,
            conditioning_data_dir=entry.mask_dir,
        )
        for entry in plan
    ]
    return ReadyTomlResult(
        files=files,
        subsets=subsets,
        subset_repeats={entry.name: entry.repeats for entry in plan},
        reg_subsets=[
            ReadySubset(name=entry.name, image_dir=entry.image_dir, image_count=entry.image_count)
            for entry in ctx.reg_plan()
        ],
    )
