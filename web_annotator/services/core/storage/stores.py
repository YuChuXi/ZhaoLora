"""元数据存储对象: 每类元数据文件一个封装类.

各类对象负责自身文件结构、默认值、校验与读写策略; 业务模块只从
``TaskRoot`` / ``Dataset`` 获取对象并调用其方法, 不接触文件路径与 JSON 原语.

Callers:
    - ``services/core/storage/layout.py:`` : 任务根与数据集布局装配.
    - ``services/dataset/runtime.py:Dataset`` : 数据集对象装配.
    - ``services/analysis/scoring.py`` / ``services/tagging/stats.py`` 等: 业务读写.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from services.core.storage.file import JsonFile
from services.core.storage.paths import CAPTIONS_FILENAME
from services.models.crop import CropImageState, CropPartRecord, CropSavedItem
from services.models.dataset import AnnotatorState
from services.models.pages import ScoreItem
from services.models.tasks import TaskEntry, TaskListFile

if TYPE_CHECKING:
    from services.dataset.workdir import WorkDir

# 内置评分项: 概率取自 WD14 标签表中同名标签, 不可删除
BUILTIN_SCORE_ITEMS: tuple[ScoreItem, ...] = (
    ScoreItem(key="csam", label="CSAM", expr='max("loli", "shota")', builtin=True),
    ScoreItem(
        key="nsfw",
        label="NSFW",
        expr='max("sensitive" * 0.33, "questionable" * 0.66, "explicit")',
        builtin=True,
    ),
)


class SettingsStore:
    """单层设置持久化: 全局缺省层与数据集覆盖层共用.

    Attributes:
        _file (JsonFile): 设置文件对象.

    Callers:
        - ``services/core/storage/layout.py:TaskRoot.settings``
        - ``services/core/storage/stores.py:DatasetSettings``
    """

    def __init__(self, file: JsonFile) -> None:
        """绑定设置文件.

        Args:
            file (JsonFile): 设置文件对象.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:TaskRoot`` / `DatasetLayout`
        """
        self._file = file

    def load(self) -> dict:
        """读取单层设置全量.

        Returns:
            dict: 键到任意 JSON 值的映射; 文件不存在时为空映射.

        Raises:
            ValueError: 设置文件顶层不是 JSON 对象.

        Callers:
            - ``services/core/storage/stores.py:SettingsStore.update``
            - ``services/core/storage/stores.py:DatasetSettings.effective``
            - ``routes/settings.py:read_global_settings``
        """
        text = self._file.read_text()
        if text is None:
            return {}
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError(f"设置文件顶层须为对象: {self._file.path}")
        return data

    def update(self, patch: dict) -> dict:
        """按键合并写入单层设置并返回合并后的全量.

        Args:
            patch (dict): 本次写入的键值映射, 键须为非空字符串, 值须可 JSON
                序列化; 同键整体替换, 未提及的键保持不变.

        Returns:
            dict: 合并后的设置全量.

        Raises:
            ValueError: 键缺失或非字符串.

        Callers:
            - ``routes/settings.py:write_settings`` / `write_global_settings`
        """
        for key in patch:
            if not isinstance(key, str) or not key:
                raise ValueError(f"设置键须为非空字符串: {key!r}")
        data = self.load()
        data.update(patch)
        self._file.write_json(data, indent=2)
        return data


class DatasetSettings:
    """数据集设置视图: 全局缺省层与数据集覆盖层的合并读写.

    读取返回两层按键合并的结果, 数据集键覆盖全局同键; 写入只作用于数据集
    覆盖层.

    Attributes:
        _global (SettingsStore): 任务根全局缺省层.
        _dataset (SettingsStore): 数据集覆盖层.

    Callers:
        - ``services/dataset/runtime.py:Dataset``
    """

    def __init__(self, global_layer: SettingsStore, dataset_layer: SettingsStore) -> None:
        """绑定两层设置存储.

        Args:
            global_layer (SettingsStore): 任务根全局缺省层.
            dataset_layer (SettingsStore): 数据集覆盖层.

        Returns:
            None

        Callers:
            - ``services/dataset/runtime.py:Dataset.__init__``
        """
        self._global = global_layer
        self._dataset = dataset_layer

    def effective(self) -> dict:
        """返回两层按键合并后的生效设置.

        Returns:
            dict: 数据集键覆盖全局同键后的全量设置.

        Callers:
            - ``routes/settings.py:read_settings``
        """
        data = self._global.load()
        data.update(self._dataset.load())
        return data

    def update(self, patch: dict) -> dict:
        """按键合并写入数据集覆盖层并返回数据集层全量.

        Args:
            patch (dict): 本次写入的键值映射.

        Returns:
            dict: 数据集层合并后的全量.

        Callers:
            - ``routes/settings.py:write_settings``
        """
        return self._dataset.update(patch)


class TaskListStore:
    """任务清单文件 ``.annotator_tasks.json`` 的读写.

    Attributes:
        _file (JsonFile): 任务清单文件对象.

    Callers:
        - ``services/core/storage/layout.py:TaskRoot.tasks``
        - ``services/state/tasks.py:TaskStore``
    """

    def __init__(self, file: JsonFile) -> None:
        """绑定任务清单文件.

        Args:
            file (JsonFile): 任务清单文件对象.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:TaskRoot.__init__``
        """
        self._file = file

    def load(self) -> list[TaskEntry]:
        """读取任务清单条目.

        Returns:
            list[TaskEntry]: 任务条目列表; 文件不存在时为空列表.

        Raises:
            json.JSONDecodeError: 文件不是合法 JSON.
            ValidationError: JSON 结构不符合模型.
            OSError: 读取失败.

        Callers:
            - ``services/state/tasks.py:TaskStore._load``
        """
        data = self._file.read_model(TaskListFile)
        return data.tasks if data is not None else []

    def save(self, entries: Iterable[TaskEntry]) -> None:
        """原子写入任务清单并自动归档旧版本.

        Args:
            entries (Iterable[TaskEntry]): 全部任务条目.

        Returns:
            None

        Raises:
            OSError: 备份或写入失败.

        Callers:
            - ``services/state/tasks.py:TaskStore._write``
        """
        self._file.write_model(TaskListFile(tasks=list(entries)))


class TranslationStore:
    """任务根共享翻译缓存 ``.translation_cache.json`` 的读写.

    缓存键为原始标签(含下划线), 值为中文译名; 查询映射同时登记下划线转空格
    的小写键, 兼容 ``lookup_zh`` 的归一化查询.

    Attributes:
        _file (JsonFile): 翻译缓存文件对象.

    Callers:
        - ``services/core/storage/layout.py:TaskRoot.translation``
        - ``services/tagging/stats.py:translate_missing_tags``
        - ``routes/tag_stats.py:stats`` / `translate_missing`
    """

    def __init__(self, file: JsonFile) -> None:
        """绑定翻译缓存文件.

        Args:
            file (JsonFile): 翻译缓存文件对象.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:TaskRoot.__init__``
        """
        self._file = file

    def raw(self) -> dict[str, str]:
        """读取原始缓存映射.

        Returns:
            dict[str, str]: 标签到中文译名的映射; 无缓存或格式非法时为空字典.

        Callers:
            - ``services/tagging/stats.py:translate_missing_tags``
            - ``services/core/storage/stores.py:TranslationStore.lookup_map``
        """
        data = self._file.read_json()
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items() if k and v}

    def save(self, mapping: dict[str, str]) -> None:
        """写入完整缓存映射并自动归档旧版本.

        Args:
            mapping (dict[str, str]): 标签到中文译名的完整映射.

        Returns:
            None

        Callers:
            - ``services/tagging/stats.py:translate_missing_tags``
        """
        self._file.write_json(mapping, indent=2)

    def lookup_map(self) -> dict[str, str]:
        """返回带归一化查询键的标签译名映射.

        只接受字符串键值, 与原查询语义一致; 下划线转空格的小写形式作为补充键.

        Returns:
            dict[str, str]: 既能按原始标签又能按下划线转空格的小写形式查询的映射.

        Callers:
            - ``routes/tag_stats.py:stats``
        """
        data = self._file.read_json()
        if not isinstance(data, dict):
            return {}
        out: dict[str, str] = {}
        for key, value in data.items():
            if not (isinstance(key, str) and isinstance(value, str) and key and value):
                continue
            out[key] = value
            normalized = " ".join(key.replace("_", " ").split()).lower()
            if normalized and normalized not in out:
                out[normalized] = value
        return out


class ModelFingerprintStore:
    """WD14 模型指纹缓存 ``.wd14_model.json`` 的读写.

    Attributes:
        _file (JsonFile): 缓存文件对象.

    Callers:
        - ``services/core/storage/layout.py:TaskRoot.model_fingerprint``
        - ``services/analysis/wd14.py:_model_fingerprint``
    """

    def __init__(self, file: JsonFile) -> None:
        """绑定模型指纹缓存文件.

        Args:
            file (JsonFile): 缓存文件对象.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:TaskRoot.__init__``
        """
        self._file = file

    def cached(self, files: dict) -> str | None:
        """查询与给定文件元信息匹配的指纹.

        Args:
            files (dict): 权重与标签表的 size / mtime_ns 元信息.

        Returns:
            str | None: 命中时返回指纹, 未命中或文件缺失时返回 None.

        Raises:
            OSError: 读取失败.
            json.JSONDecodeError: 文件不是合法 JSON.

        Callers:
            - ``services/analysis/wd14.py:_model_fingerprint``
        """
        if not self._file.exists():
            return None
        data = self._file.read_json()
        if data.get("files") == files:
            return str(data["fingerprint"])
        return None

    def store(self, files: dict, fingerprint: str) -> None:
        """写入模型指纹缓存并自动归档旧版本.

        Args:
            files (dict): 权重与标签表的 size / mtime_ns 元信息.
            fingerprint (str): 模型指纹.

        Returns:
            None

        Callers:
            - ``services/analysis/wd14.py:_model_fingerprint``
        """
        self._file.write_json({"files": files, "fingerprint": fingerprint}, indent=2)


class CaptionStore:
    """数据集各工作目录 ``captions.json`` 的描述映射存储.

    Callers:
        - ``services/dataset/runtime.py:Dataset.captions``
        - ``services/analysis/caption.py`` / ``services/dataset/listing.py`` /
          ``services/ready.py`` / ``routes/caption.py``
    """

    def load(self, work: "WorkDir") -> dict[str, list[str]]:
        """读取工作目录的描述映射.

        Args:
            work (WorkDir): 工作目录对象.

        Returns:
            dict[str, list[str]]: 文件名的描述列表; 文件不存在时为空字典.

        Raises:
            json.JSONDecodeError: 文件不是合法 JSON.
            OSError: 读取失败.

        Callers:
            - ``services/analysis/caption.py:run_caption``
            - ``services/dataset/listing.py:build_items``
            - ``services/ready.py:subdir_mask_stats``
            - ``routes/caption.py:delete_many``
        """
        file = JsonFile(work.path / CAPTIONS_FILENAME)
        text = file.read_text()
        if text is None:
            return {}
        data = json.loads(text)
        return {str(name): [str(c) for c in captions] for name, captions in data.items()}

    def save(self, work: "WorkDir", data: dict[str, list[str]]) -> None:
        """把完整的描述映射写入工作目录的 ``captions.json``.

        键按文件名排序后整体原子写入, 使文件内容稳定且不会出现半截结果. 并行
        分发时调用方须持有该目录的写入锁, 由内存映射整体写入, 避免并发读-改-写
        互相覆盖.

        Args:
            work (WorkDir): 工作目录对象.
            data (dict[str, list[str]]): 文件名 → 描述列表的完整映射.

        Returns:
            None

        Raises:
            OSError: 写入失败.

        Callers:
            - ``services/analysis/caption.py:run_caption``
            - ``routes/caption.py:delete_many``
        """
        ordered = {key: data[key] for key in sorted(data)}
        JsonFile(work.path / CAPTIONS_FILENAME).write_json(ordered, indent=2)


class MaskTemplateStore:
    """数据集蒙板模板文件 ``.mask_templates.json`` 的读写.

    Attributes:
        _file (JsonFile): 模板文件对象.

    Callers:
        - ``services/dataset/runtime.py:Dataset.mask_templates``
        - ``routes/alpha_paint.py``
    """

    def __init__(self, file: JsonFile) -> None:
        """绑定蒙板模板文件.

        Args:
            file (JsonFile): 模板文件对象.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:DatasetLayout.mask_templates``
        """
        self._file = file

    def load(self) -> list[dict]:
        """读取数据集模板.

        Returns:
            list[dict]: 模板项列表(含 slot/w/h/value/image_b64); 文件不存在或
                字段缺失时为空列表.

        Raises:
            json.JSONDecodeError: 文件不是合法 JSON.
            OSError: 读取失败.

        Callers:
            - ``routes/alpha_paint.py:get_templates``
        """
        data = self._file.read_json()
        if data is None:
            return []
        templates = data.get("templates", [])
        return templates if isinstance(templates, list) else []

    def save(self, templates: list[dict]) -> None:
        """原子写入数据集模板并自动归档旧版本.

        Args:
            templates (list[dict]): 模板项全量列表(≤10).

        Returns:
            None

        Raises:
            OSError: 备份或写入失败.

        Callers:
            - ``routes/alpha_paint.py:set_templates``
        """
        self._file.write_json({"templates": templates}, indent=None)


def _rel_key(value: object) -> str:
    """把分数文件的键规范为数据集根相对路径.

    Args:
        value (object): 文件中的原始键.

    Returns:
        str: 正斜杠分隔、去除前导斜杠的相对路径.

    Callers:
        - ``services/core/storage/stores.py:ScoreStore.aesthetic_scores`` /
          `save_aesthetic_scores` / `item_scores` / `save_item_scores`
    """
    return str(value).replace("\\", "/").lstrip("/")


def _read_json_object(file: JsonFile) -> dict | None:
    """读取 JSON 元数据文件的根对象.

    Args:
        file (JsonFile): JSON 元数据文件对象.

    Returns:
        dict | None: 根对象; 文件不存在时为 None.

    Raises:
        TypeError: 根节点不是对象.

    Callers:
        - ``services/core/storage/stores.py:ScoreStore.aesthetic_scores`` /
          `item_scores` / `score_items`
    """
    if not file.exists():
        return None
    data = file.read_json()
    if not isinstance(data, dict):
        raise TypeError(f"JSON 根节点必须是对象: {file.path}")
    return data


class ScoreStore:
    """数据集评分数据存储: 评分项定义、美学分数与评分项结果.

    评分项定义启用自动备份; 评分结果与美学分数属于可重算的派生数据, 不备份.

    Attributes:
        _items (JsonFile): 自定义评分项定义文件 ``.annotator_scoring.json``.
        _aesthetic (JsonFile): 美学分数文件 ``.aesthetic_scores.json``.
        _results (JsonFile): 评分项结果文件 ``.score_results.json``.

    Callers:
        - ``services/dataset/runtime.py:Dataset.scoring``
        - ``services/analysis/scoring.py`` / ``services/dataset/listing.py`` /
          ``routes/scoring.py`` / ``routes/tag_stats.py``
    """

    def __init__(self, items: JsonFile, aesthetic: JsonFile, results: JsonFile) -> None:
        """绑定评分项定义、美学分数与评分项结果文件.

        Args:
            items (JsonFile): 评分项定义文件.
            aesthetic (JsonFile): 美学分数文件.
            results (JsonFile): 评分项结果文件.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:DatasetLayout.scoring``
        """
        self._items = items
        self._aesthetic = aesthetic
        self._results = results

    def aesthetic_scores(self) -> dict[str, float]:
        """读取美学分数映射.

        Returns:
            dict[str, float]: 相对路径到分数的映射; 文件不存在时为空字典.

        Raises:
            TypeError: JSON 根节点不是对象.

        Callers:
            - ``services/analysis/scoring.py:_run_aesthetic_scoring`` /
              `build_score_results`
            - ``services/dataset/listing.py:build_items``
            - ``routes/scoring.py:dirs``
            - ``routes/tag_stats.py:clean`` / `batch_edit`
        """
        data = _read_json_object(self._aesthetic)
        if data is None:
            return {}
        return {_rel_key(k): float(v) for k, v in data.items()}

    def save_aesthetic_scores(self, scores: dict[str, float]) -> None:
        """写入美学分数映射.

        Args:
            scores (dict[str, float]): 相对路径到分数的映射.

        Returns:
            None

        Raises:
            OSError: 写入失败.

        Callers:
            - ``services/analysis/scoring.py:_run_aesthetic_scoring``
        """
        clean = {_rel_key(k): round(float(v), 6) for k, v in scores.items()}
        self._aesthetic.write_json(clean, indent=2, sort_keys=True)

    def item_scores(self) -> dict[str, dict[str, float]]:
        """读取各评分项的结果缓存.

        Returns:
            dict[str, dict[str, float]]: 评分项 key → ``{相对路径: 分数}``;
                文件不存在时为空映射.

        Raises:
            TypeError: 文件结构不是两层对象.

        Callers:
            - ``services/analysis/scoring.py:_run_wd14_scoring`` /
              `build_score_results` / `delete_score_item`
            - ``services/dataset/listing.py:build_items``
            - ``routes/scoring.py:dirs``
        """
        data = _read_json_object(self._results)
        if data is None:
            return {}
        result: dict[str, dict[str, float]] = {}
        for key, values in data.items():
            if not isinstance(values, dict):
                raise TypeError(f"评分结果 {key} 必须是对象: {self._results.path}")
            result[str(key)] = {_rel_key(p): float(v) for p, v in values.items()}
        return result

    def save_item_scores(self, scores: dict[str, dict[str, float]]) -> None:
        """写入各评分项的结果缓存.

        Args:
            scores (dict[str, dict[str, float]]): 评分项 key → ``{相对路径: 分数}``.

        Returns:
            None

        Raises:
            OSError: 写入失败.

        Callers:
            - ``services/analysis/scoring.py:_run_wd14_scoring`` / `delete_score_item`
        """
        clean = {
            str(key): {_rel_key(p): round(float(v), 6) for p, v in values.items()}
            for key, values in scores.items()
        }
        self._results.write_json(clean, indent=2, sort_keys=True)

    def score_items(self) -> list[ScoreItem]:
        """读取数据集的自定义评分项并与内置项合并.

        Returns:
            list[ScoreItem]: 内置项在前、自定义项在后.

        Raises:
            TypeError: 定义文件结构非法.
            ValueError: 自定义 key 与内置或彼此重复.

        Callers:
            - ``services/analysis/scoring.py:_run_wd14_scoring``
            - ``routes/scoring.py:dirs`` / `items` / `create_item` / `delete_item` /
              `results`
        """
        data = _read_json_object(self._items)
        if data is None:
            return list(BUILTIN_SCORE_ITEMS)
        raw = data.get("items", [])
        if not isinstance(raw, list):
            raise TypeError(f"评分项 items 必须是数组: {self._items.path}")
        custom = [ScoreItem.model_validate({**item, "builtin": False}) for item in raw]
        keys = [item.key for item in custom]
        if len(set(keys)) != len(keys):
            raise ValueError(f"评分项 key 重复: {keys}")
        reserved = {item.key for item in BUILTIN_SCORE_ITEMS} & set(keys)
        if reserved:
            raise ValueError(f"评分项 key 与内置项冲突: {sorted(reserved)}")
        return [*BUILTIN_SCORE_ITEMS, *custom]

    def save_score_items(self, items: list[ScoreItem]) -> None:
        """把自定义评分项写入数据集定义文件.

        Args:
            items (list[ScoreItem]): 全部评分项; 内置项不写入.

        Returns:
            None

        Raises:
            OSError: 备份或写入失败.

        Callers:
            - ``services/analysis/scoring.py:create_score_item`` / `delete_score_item`
        """
        custom = [
            {"key": item.key, "label": item.label, "expr": item.expr}
            for item in items
            if not item.builtin
        ]
        self._items.write_json({"items": custom}, indent=2, sort_keys=True)


class CropRecordStore:
    """单张源图的裁剪输出记录 ``.crops/{stem}.json`` 的读写.

    Attributes:
        _directory (Path): 裁剪记录目录.

    Callers:
        - ``services/dataset/runtime.py:Dataset.crops``
        - ``routes/crop.py``
    """

    def __init__(self, directory: Path) -> None:
        """绑定裁剪记录目录.

        Args:
            directory (Path): 裁剪记录目录.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:DatasetLayout.crops``
        """
        self._directory = directory

    def _file(self, stem: str) -> JsonFile:
        """返回指定源图的记录文件对象.

        Args:
            stem (str): 源图文件名 stem.

        Returns:
            JsonFile: 裁剪记录文件对象.

        Callers:
            - ``services/core/storage/stores.py:CropRecordStore.load`` / `save`
        """
        return JsonFile(self._directory / f"{stem}.json")

    def load(self, stem: str) -> CropImageState:
        """读取单张源图的裁剪输出记录.

        Args:
            stem (str): 源图文件名 stem.

        Returns:
            CropImageState: 部位输出记录; 无记录文件时返回空状态.

        Raises:
            pydantic.ValidationError: 记录文件内容与结构不符.

        Callers:
            - ``routes/crop.py:get_crop_state``
            - ``services/core/storage/stores.py:CropRecordStore.record``
        """
        meta = self._file(stem).read_model(CropImageState)
        return meta if meta is not None else CropImageState(stem=stem)

    def save(self, stem: str, state: CropImageState) -> None:
        """写入单张源图的裁剪输出记录.

        Args:
            stem (str): 源图文件名 stem.
            state (CropImageState): 部位输出记录.

        Returns:
            None

        Callers:
            - ``services/core/storage/stores.py:CropRecordStore.record``
        """
        self._file(stem).write_model(state)

    def record(self, stem: str, saved: list[CropSavedItem]) -> None:
        """把本轮保存的输出记录合并写入 ``.crops/{stem}.json``.

        同名部位覆盖旧记录, 其余部位保持不变.

        Args:
            stem (str): 源图文件名 stem.
            saved (list[CropSavedItem]): 本轮保存的输出列表, 输出目录名作部位键.

        Returns:
            None

        Callers:
            - ``routes/crop.py:save_crops``
        """
        state = self.load(stem)
        for item in saved:
            state.parts[Path(item.file).parent.name] = CropPartRecord(crop=item.crop, size=item.size)
        self.save(stem, state)


class AnnotatorStateStore:
    """数据集标注状态文件 ``.annotator_state.json`` 的读写.

    Attributes:
        _file (JsonFile): 状态文件对象.

    Callers:
        - ``services/dataset/runtime.py:Dataset.state_store``
        - ``services/state/annotator.py:StateManager``
    """

    def __init__(self, file: JsonFile) -> None:
        """绑定标注状态文件.

        Args:
            file (JsonFile): 状态文件对象.

        Returns:
            None

        Callers:
            - ``services/core/storage/layout.py:DatasetLayout.state``
        """
        self._file = file

    def load(self) -> AnnotatorState:
        """读取标注状态.

        Returns:
            AnnotatorState: 当前状态; 文件不存在时为空状态.

        Raises:
            pydantic.ValidationError: JSON 结构不符合模型.
            json.JSONDecodeError: 文件不是合法 JSON.
            OSError: 读取失败.

        Callers:
            - ``services/state/annotator.py:StateManager.get``
        """
        state = self._file.read_model(AnnotatorState)
        return state if state is not None else AnnotatorState()

    def save(self, state: AnnotatorState) -> None:
        """写入标注状态并自动归档旧版本.

        Args:
            state (AnnotatorState): 待写入的状态对象.

        Returns:
            None

        Raises:
            OSError: 备份或写入失败.

        Callers:
            - ``services/state/annotator.py:StateManager._write``
        """
        self._file.write_model(state)
