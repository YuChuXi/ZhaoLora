import type { ScoreItem, SortKey } from './types';

/**
 * 名称自然序比较.
 *
 * Args:
 *   a ({ stem: string }): 左侧条目.
 *   b ({ stem: string }): 右侧条目.
 *
 * Returns:
 *   number: 比较结果.
 *
 * Callers:
 *   - `lib/sort.ts:sortItems`
 */
export function compareName(a: { stem: string }, b: { stem: string }): number {
  return a.stem.localeCompare(b.stem, 'en', { numeric: true });
}

/**
 * 取数值字段, 缺失时使用回落值.
 *
 * Args:
 *   value (number | null | undefined): 原始值.
 *   fallback (number): 缺失时的回落值.
 *
 * Returns:
 *   number: 数值.
 *
 * Callers:
 *   - `lib/sort.ts:compareBy`
 */
function numeric(value: number | null | undefined, fallback: number): number {
  return typeof value === 'number' ? value : fallback;
}

/**
 * 通用排序: 主键相同或不可比时回退名称自然序.
 *
 * Args:
 *   items (T[]): 原始条目.
 *   compare (function): 主键比较函数; 返回 0 表示交由名称回退.
 *   pending (function | undefined): 未处理条目的判定; 给定时该组恒定排在前面.
 *
 * Returns:
 *   T[]: 排序后的新数组, 不修改入参.
 *
 * Callers:
 *   - `lib/sort.ts:sortItems`
 */
function sortBy<T extends { stem: string }>(
  items: T[],
  compare: (a: T, b: T) => number,
  pending?: (item: T) => boolean,
): T[] {
  const out = items.slice();
  out.sort((a, b) => {
    if (pending) {
      const pa = pending(a);
      const pb = pending(b);
      if (pa !== pb) return pa ? -1 : 1;
    }
    return compare(a, b) || compareName(a, b);
  });
  return out;
}

/** 参与排序的最小字段集, 与后端图片列表项对齐. */
interface SortableImage {
  path: string;
  stem: string;
  width: number;
  height: number;
  posted_at: string;
  aesthetic: number | null;
  scores: Record<string, number>;
}

/**
 * 按排序键构造主键比较函数.
 *
 * Args:
 *   key (SortKey): 排序键.
 *   scores (Record<string, number> | undefined): 搜索分值表, 仅 `search` 键使用.
 *
 * Returns:
 *   function | null: 比较函数; 无主键可比较时返回 null, 由名称回退处理.
 *
 * Callers:
 *   - `lib/sort.ts:sortItems`
 */
function compareBy(
  key: SortKey,
  scores?: Record<string, number>,
): ((a: SortableImage, b: SortableImage) => number) | null {
  if (key === 'search') {
    if (!scores) return null;
    return (a, b) =>
      numeric(scores[b.path], Number.NEGATIVE_INFINITY) -
      numeric(scores[a.path], Number.NEGATIVE_INFINITY);
  }
  if (key === 'posted') {
    return (a, b) => {
      if (a.posted_at === b.posted_at) return 0;
      if (!a.posted_at !== !b.posted_at) return a.posted_at ? -1 : 1;
      return a.posted_at < b.posted_at ? 1 : -1;
    };
  }
  if (key === 'aesthetic') {
    return (a, b) => numeric(b.aesthetic, -1) - numeric(a.aesthetic, -1);
  }
  if (key === 'pixels') {
    return (a, b) => b.width * b.height - a.width * a.height;
  }
  if (key.startsWith('score:')) {
    const name = key.slice(6);
    return (a, b) => numeric(b.scores[name], -1) - numeric(a.scores[name], -1);
  }
  return null;
}

/**
 * 排序图片列表.
 *
 * 主键相同或不可比时按名称自然序; 给定 `pending` 时该组恒定排在前面,
 * 两条目同组时才比较主键.
 *
 * Args:
 *   items (T[]): 原始条目.
 *   key (SortKey): 排序键.
 *   options ({ scores?: Record<string, number>; pending?: (item: T) => boolean }):
 *     搜索分值表与未处理条目判定.
 *
 * Returns:
 *   T[]: 排序后的新数组.
 *
 * Callers:
 *   - `filter/useFilterPage.ts:useFilterPage`
 *   - `pages/crop/CropPage.tsx:CropPage`
 *   - `pages/paint/PaintPage.tsx:PaintPage`
 */
export function sortItems<T extends SortableImage>(
  items: T[],
  key: SortKey,
  options: {
    scores?: Record<string, number>;
    pending?: (item: T) => boolean;
  } = {},
): T[] {
  const compare = compareBy(key, options.scores);
  return sortBy(items, compare ?? (() => 0), options.pending);
}

/** 图片列表排序方式: 与筛选页共用, 不含搜索项. */
export type ImageSortKey = Exclude<SortKey, 'search'>;

/** 排序偏好: 排序键与是否把未标注图片前置. */
export interface ImageSortConfig {
  key: ImageSortKey;
  pendingFirst: boolean;
}

/** 排序键的展示名, 顺序即下拉顺序. */
const IMAGE_SORT_OPTIONS: Array<{ value: ImageSortKey; label: string }> = [
  { value: 'name', label: '名称' },
  { value: 'posted', label: '时间' },
  { value: 'aesthetic', label: '美学' },
  { value: 'pixels', label: '像素' },
];

/**
 * 拼接基础排序键与数据集评分项, 作为页面下拉的完整选项.
 *
 * Args:
 *   scoreItems (ScoreItem[]): 数据集评分项.
 *
 * Returns:
 *   Array<{ value: ImageSortKey; label: string }>: 排序选项.
 *
 * Callers:
 *   - `pages/crop/CropPage.tsx:CropPage`
 *   - `pages/paint/PaintPage.tsx:PaintPage`
 */
export function imageSortOptions(
  scoreItems: ScoreItem[],
): Array<{ value: ImageSortKey; label: string }> {
  return [
    ...IMAGE_SORT_OPTIONS,
    ...scoreItems.map((item) => ({
      value: `score:${item.key}` as ImageSortKey,
      label: item.label,
    })),
  ];
}

/**
 * 从数据集设置中读取排序偏好.
 *
 * Args:
 *   value (unknown): 页面设置中承载排序配置的对象.
 *
 * Returns:
 *   ImageSortConfig: 补全缺省值后的排序配置.
 *
 * Callers:
 *   - `pages/crop/CropPage.tsx:CropPage`
 *   - `pages/paint/PaintPage.tsx:PaintPage`
 */
export function readImageSort(value: unknown): ImageSortConfig {
  const source = (value && typeof value === 'object' ? value : {}) as Record<string, unknown>;
  const raw = typeof source.sort === 'string' ? source.sort : '';
  const valid =
    raw === 'name' ||
    raw === 'posted' ||
    raw === 'aesthetic' ||
    raw === 'pixels' ||
    raw.startsWith('score:');
  return {
    key: valid ? (raw as ImageSortKey) : 'name',
    pendingFirst: source.pending_first !== false,
  };
}

/**
 * 把排序偏好序列化为数据集设置字段.
 *
 * Args:
 *   config (ImageSortConfig): 排序配置.
 *
 * Returns:
 *   { sort: ImageSortKey; pending_first: boolean }: 数据集设置片段.
 *
 * Callers:
 *   - `pages/crop/CropPage.tsx:CropPage`
 *   - `pages/paint/PaintPage.tsx:PaintPage`
 */
export function imageSortPayload(config: ImageSortConfig): {
  sort: ImageSortKey;
  pending_first: boolean;
} {
  return { sort: config.key, pending_first: config.pendingFirst };
}

/**
 * 按配置排序图片列表并前置未标注项.
 *
 * Args:
 *   items (T[]): 原始条目.
 *   config (ImageSortConfig): 排序配置.
 *   marked (function): 判定条目是否已标注.
 *
 * Returns:
 *   T[]: 排序后的新数组.
 *
 * Callers:
 *   - `pages/crop/CropPage.tsx:CropPage`
 *   - `pages/paint/PaintPage.tsx:PaintPage`
 */
export function sortImages<T extends SortableImage>(
  items: T[],
  config: ImageSortConfig,
  marked: (item: T) => boolean,
): T[] {
  return sortItems(items, config.key, {
    pending: config.pendingFirst ? (item) => !marked(item) : undefined,
  });
}
