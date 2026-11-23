import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '@/lib/api';
import { NavBar, NavLink } from '@/components/Nav';
import { Button } from '@/components/ui/button';
import { Toast, useNotifier } from '@/components/ui/toast';
import {
  findActiveStorageScan,
  startStorageScan,
  type DatasetStorage,
  type StorageReport,
} from './storageApi';

type GroupMode = 'dataset' | 'category';

interface Segment {
  key: string;
  label: string;
  size: number;
  color: string;
}

interface CategoryGroup {
  key: string;
  label: string;
  size: number;
  files: number;
  datasets: Array<{ name: string; size: number }>;
}

interface TreemapRect {
  key: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

interface TreemapItem {
  key: string;
  label: string;
  size: number;
  color: string;
  rowId: string;
  expandKey: string;
  aggregate?: boolean;
}

interface ScanProgress {
  done: number;
  total: number;
  message: string;
}

const FIXED_COLORS: Record<string, string> = {
  images: '#3b82f6',
  mask: '#a855f7',
  crops: '#06b6d4',
  trash: '#ef4444',
  thumbnails: '#f59e0b',
  wd14: '#84cc16',
  train_cache: '#ec4899',
  crop_meta: '#14b8a6',
  video: '#eab308',
  video_cache: '#f97316',
  meta: '#64748b',
  root_files: '#60a5fa',
  other: '#475569',
  'root:packed': '#8b5cf6',
  'root:logs': '#f43f5e',
  'root:cache': '#22d3ee',
  'root:root_files': '#64748b',
  'root:other': '#475569',
};

/** 表格列宽：名称、条形、容量、第四列（文件数或占比）统一对齐. */
const NAME_COL = 'w-[12rem]';
const SIZE_COL = 'w-20';
const META_COL = 'w-16';

/**
 * 按类别标识取稳定的展示颜色.
 *
 * Args:
 *   key (string): 类别标识。
 *
 * Returns:
 *   string: CSS 颜色值。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 各排行与构成条。
 */
function colorFor(key: string): string {
  return FIXED_COLORS[key] ?? '#64748b';
}

/**
 * 把字节数格式化为易读单位.
 *
 * Args:
 *   bytes (number): 字节数。
 *
 * Returns:
 *   string: 带单位的容量文本。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 概览、排行与明细。
 */
function formatSize(bytes: number): string {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  const text = index === 0 ? String(Math.round(value)) : value.toFixed(value >= 100 ? 0 : 1);
  return `${text} ${units[index]}`;
}

/**
 * 计算占比文本.
 *
 * Args:
 *   part (number): 分子。
 *   total (number): 分母。
 *
 * Returns:
 *   string: 保留一位小数的百分比。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 构成与类别排行。
 */
function share(part: number, total: number): string {
  return total > 0 ? `${((part / total) * 100).toFixed(1)}%` : '0%';
}

/**
 * 提取异常的可读文本.
 *
 * Args:
 *   error (unknown): 捕获到的异常。
 *
 * Returns:
 *   string: 异常消息。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 初始化与扫描流程。
 */
function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * 占比条：各段按各自占比铺满容器.
 *
 * Args:
 *   segments (Segment[]): 各段内容，按顺序绘制。
 *   total (number): 占比计算的总量。
 *   className (string | undefined): 附加类名。
 *
 * Returns:
 *   JSX.Element: 条形图节点。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 全局构成、数据集与类别行。
 */
function ShareBar({
  segments,
  total,
  className,
}: {
  segments: Segment[];
  total: number;
  className?: string;
}) {
  const visible = segments.filter((segment) => segment.size > 0);
  return (
    <div className={`h-2 w-full overflow-hidden rounded-sm bg-[#0a1a30] ${className ?? ''}`}>
      <div className="flex h-full">
        {visible.map((segment) => (
          <div
            key={segment.key}
            title={`${segment.label} · ${formatSize(segment.size)}`}
            className="h-full"
            style={{
              width: `${total > 0 ? (segment.size / total) * 100 : 0}%`,
              backgroundColor: segment.color,
            }}
          />
        ))}
      </div>
    </div>
  );
}

/**
 * 环形图：按类别弧长展示全局构成，中心标注总占用.
 *
 * Args:
 *   segments (Segment[]): 各段构成，按顺序绘制。
 *   total (number): 总字节数。
 *
 * Returns:
 *   JSX.Element: 环形图节点。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 全局构成区。
 */
function Donut({ segments, total }: { segments: Segment[]; total: number }) {
  const radius = 62;
  const thickness = 20;
  const circumference = 2 * Math.PI * radius;
  let offset = 0;
  return (
    <svg viewBox="0 0 180 180" className="h-[180px] w-[180px] shrink-0 text-foreground">
      <circle cx="90" cy="90" r={radius} fill="none" stroke="#0a1a30" strokeWidth={thickness} />
      {segments
        .filter((segment) => segment.size > 0)
        .map((segment) => {
          const length = total > 0 ? (segment.size / total) * circumference : 0;
          const dash = Math.max(length - 1, 0);
          const arc = (
            <circle
              key={segment.key}
              cx="90"
              cy="90"
              r={radius}
              fill="none"
              stroke={segment.color}
              strokeWidth={thickness}
              strokeDasharray={`${dash} ${circumference - dash}`}
              strokeDashoffset={-offset}
              transform="rotate(-90 90 90)"
            >
              <title>{`${segment.label} · ${formatSize(segment.size)}`}</title>
            </circle>
          );
          offset += length;
          return arc;
        })}
      <text
        x="90"
        y="86"
        textAnchor="middle"
        className="fill-current"
        fontSize="15"
        fontWeight="600"
      >
        {formatSize(total)}
      </text>
      <text x="90" y="104" textAnchor="middle" className="fill-current opacity-60" fontSize="10">
        总占用
      </text>
    </svg>
  );
}

/**
 * 二叉树切分的矩形树图：面积表示容量，兼顾横纵比.
 *
 * Args:
 *   items (Array<{ key: string; size: number }>): 待布局项，需按容量降序。
 *   x (number): 区域左上角横坐标。
 *   y (number): 区域左上角纵坐标。
 *   w (number): 区域宽度。
 *   h (number): 区域高度。
 *
 * Returns:
 *   TreemapRect[]: 每项的百分比矩形。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx:Treemap`
 */
function treemapRects(
  items: Array<{ key: string; size: number }>,
  x = 0,
  y = 0,
  w = 100,
  h = 100,
): TreemapRect[] {
  const visible = items.filter((item) => item.size > 0);
  if (!visible.length) return [];
  if (visible.length === 1) {
    return [{ key: visible[0].key, x, y, w, h }];
  }
  const total = visible.reduce((sum, item) => sum + item.size, 0);
  let accumulated = 0;
  let split = 0;
  for (let i = 0; i < visible.length - 1; i += 1) {
    accumulated += visible[i].size;
    split = i;
    if (accumulated >= total / 2) break;
  }
  const first = visible.slice(0, split + 1);
  const second = visible.slice(split + 1);
  const firstTotal = first.reduce((sum, item) => sum + item.size, 0);
  const ratio = firstTotal / total;
  if (w >= h) {
    const firstWidth = w * ratio;
    return [
      ...treemapRects(first, x, y, firstWidth, h),
      ...treemapRects(second, x + firstWidth, y, w - firstWidth, h),
    ];
  }
  const firstHeight = h * ratio;
  return [
    ...treemapRects(first, x, y, w, firstHeight),
    ...treemapRects(second, x, y + firstHeight, w, h - firstHeight),
  ];
}

/**
 * 合并小块，避免矩形树图出现大量无法辨认的碎片.
 *
 * Args:
 *   items (TreemapItem[]): 原始项。
 *   minShare (number): 单独成块的最小占比。
 *   maxBlocks (number): 单独成块的最大数量。
 *
 * Returns:
 *   TreemapItem[]: 保留项与一个聚合项，按容量降序排列。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 分布区。
 */
function aggregateTreemap(
  items: TreemapItem[],
  minShare: number,
  maxBlocks: number,
): TreemapItem[] {
  const total = items.reduce((sum, item) => sum + item.size, 0);
  if (!total) return [];
  const sorted = [...items].sort((a, b) => b.size - a.size);
  const kept = sorted.filter((item) => item.size / total >= minShare).slice(0, maxBlocks);
  const keptKeys = new Set(kept.map((item) => item.key));
  const rest = sorted.filter((item) => !keptKeys.has(item.key));
  if (!rest.length) return kept;
  const restSize = rest.reduce((sum, item) => sum + item.size, 0);
  return [
    ...kept,
    {
      key: 'rest',
      label: `其余 ${rest.length} 项`,
      size: restSize,
      color: '#475569',
      rowId: '',
      expandKey: '',
      aggregate: true,
    },
  ].sort((a, b) => b.size - a.size);
}

/**
 * 矩形树图：块面积表示容量，点击定位到明细行.
 *
 * Args:
 *   items (TreemapItem[]): 待展示项，需按容量降序。
 *   total (number): 全部项合计，用于占比提示。
 *   activeKey (string | null): 当前展开项对应的键。
 *   onSelect (function): 点击回调。
 *
 * Returns:
 *   JSX.Element: 矩形树图节点。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 分布区。
 */
function Treemap({
  items,
  total,
  activeKey,
  onSelect,
}: {
  items: TreemapItem[];
  total: number;
  activeKey: string | null;
  onSelect: (item: TreemapItem) => void;
}) {
  const rects = treemapRects(items.map((item) => ({ key: item.key, size: item.size })));
  const byKey = new Map(items.map((item) => [item.key, item]));
  return (
    <div className="relative h-[260px] w-full overflow-hidden rounded-md border border-border bg-[#0a1a30]">
      {rects.map((rect) => {
        const item = byKey.get(rect.key);
        if (!item) return null;
        const active = activeKey === item.expandKey;
        return (
          <button
            key={rect.key}
            disabled={item.aggregate}
            className={`absolute overflow-hidden p-1 text-left ${
              item.aggregate ? 'cursor-default' : ''
            } ${
              active
                ? '-outline-offset-1 outline outline-1 outline-white'
                : 'hover:-outline-offset-1 hover:outline hover:outline-1 hover:outline-white/40'
            }`}
            style={{
              left: `${rect.x}%`,
              top: `${rect.y}%`,
              width: `${rect.w}%`,
              height: `${rect.h}%`,
              backgroundColor: item.color,
            }}
            title={`${item.label} · ${formatSize(item.size)} · ${share(item.size, total)}`}
            onClick={() => onSelect(item)}
          >
            <span className="absolute inset-0 bg-[#0a1a30]/35" />
            <span className="relative flex h-full flex-col gap-0.5">
              {rect.w > 5 && rect.h > 9 ? (
                <span className="truncate text-[11px] font-medium text-white">{item.label}</span>
              ) : null}
              {rect.w > 9 && rect.h > 16 ? (
                <span className="truncate text-[10px] text-white/75">
                  {formatSize(item.size)} · {share(item.size, total)}
                </span>
              ) : null}
            </span>
          </button>
        );
      })}
    </div>
  );
}

/**
 * 概览指标.
 *
 * Args:
 *   label (string): 指标名。
 *   value (string): 指标值。
 *   hint (string | undefined): 补充说明。
 *
 * Returns:
 *   JSX.Element: 指标节点。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 概览区。
 */
function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-xs text-muted-foreground">
        {label}
        {hint ? <span className="ml-1 text-[11px]">（{hint}）</span> : null}
      </span>
      <span className="text-lg font-semibold tabular-nums">{value}</span>
    </div>
  );
}

/**
 * 全局构成的一行：色块、名称、容量与占比.
 *
 * Args:
 *   segment (Segment): 类别构成。
 *   total (number): 全局总量。
 *
 * Returns:
 *   JSX.Element: 图例行节点。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 全局构成区。
 */
function CompositionRow({ segment, total }: { segment: Segment; total: number }) {
  return (
    <div className="flex items-center gap-3 py-1 text-xs">
      <span
        className="h-2.5 w-2.5 shrink-0 rounded-sm"
        style={{ backgroundColor: segment.color }}
      />
      <span className="w-32 shrink-0 truncate" title={segment.label}>
        {segment.label}
      </span>
      <span className="flex-1" />
      <span className={`${SIZE_COL} shrink-0 text-right tabular-nums`}>
        {formatSize(segment.size)}
      </span>
      <span className={`${META_COL} shrink-0 text-right tabular-nums text-muted-foreground`}>
        {share(segment.size, total)}
      </span>
    </div>
  );
}

/**
 * 数据集展开后的用途明细；图像目录直接列出各子目录，无需再次点击.
 *
 * Args:
 *   dataset (DatasetStorage): 数据集统计。
 *
 * Returns:
 *   JSX.Element: 用途明细节点。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 按数据集视图的展开区。
 */
function DatasetDetail({ dataset }: { dataset: DatasetStorage }) {
  const categories = dataset.categories.filter((category) => category.size > 0);
  return (
    <div className="flex flex-col gap-0.5 pb-2 pl-6 pr-3">
      {categories.map((category) => {
        const showItems =
          category.items.length > 1 ||
          (category.items.length === 1 && category.items[0].name !== 'main');
        return (
          <div key={category.key} className="flex flex-col gap-0.5">
            <div className="flex items-center gap-3 py-0.5 text-xs">
              <span className="w-[11rem] shrink-0 truncate pl-2" title={category.label}>
                {category.label}
              </span>
              <span className="flex-1" />
              <span className={`${SIZE_COL} shrink-0 text-right tabular-nums`}>
                {formatSize(category.size)}
              </span>
              <span
                className={`${META_COL} shrink-0 text-right tabular-nums text-muted-foreground`}
              >
                {category.files}
              </span>
            </div>
            {showItems ? (
              <div className="flex flex-col gap-0.5">
                {category.items.map((item) => (
                  <div
                    key={item.name}
                    className="flex items-center gap-3 text-[11px] text-muted-foreground"
                  >
                    <span className="w-[10.5rem] shrink-0 truncate pl-6" title={item.name}>
                      ↳ {item.name}
                    </span>
                    <span className="flex-1" />
                    <span className={`${SIZE_COL} shrink-0 text-right tabular-nums`}>
                      {formatSize(item.size)}
                    </span>
                    <span className={`${META_COL} shrink-0 text-right tabular-nums`}>
                      {item.files}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

/**
 * 按类别聚合全部数据集与任务根保留项.
 *
 * Args:
 *   report (StorageReport): 扫描结果。
 *
 * Returns:
 *   CategoryGroup[]: 按容量降序排列的类别分组。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 按类别视图。
 */
function buildCategoryGroups(report: StorageReport): CategoryGroup[] {
  const groups = new Map<string, CategoryGroup>();
  const add = (key: string, label: string, size: number, files: number, owner: string) => {
    if (size <= 0) return;
    const group = groups.get(key) ?? { key, label, size: 0, files: 0, datasets: [] };
    group.size += size;
    group.files += files;
    group.datasets.push({ name: owner, size });
    groups.set(key, group);
  };
  for (const dataset of report.datasets) {
    for (const category of dataset.categories) {
      add(category.key, category.label, category.size, category.files, dataset.name);
    }
  }
  for (const category of report.reserved) {
    add(`root:${category.key}`, category.label, category.size, category.files, '任务根');
  }
  const result = [...groups.values()];
  for (const group of result) group.datasets.sort((a, b) => b.size - a.size);
  return result.sort((a, b) => b.size - a.size);
}

/**
 * 汇总全局构成：数据集按用途类别累加，任务根保留项单列.
 *
 * Args:
 *   report (StorageReport): 扫描结果。
 *
 * Returns:
 *   Segment[]: 按容量降序排列的构成段。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 全局构成区。
 */
function buildComposition(report: StorageReport): Segment[] {
  const totals = new Map<string, { label: string; size: number }>();
  const add = (key: string, label: string, size: number) => {
    const item = totals.get(key) ?? { label, size: 0 };
    item.size += size;
    totals.set(key, item);
  };
  for (const dataset of report.datasets) {
    for (const category of dataset.categories) {
      add(category.key, category.label, category.size);
    }
  }
  for (const category of report.reserved) {
    add(`root:${category.key}`, category.label, category.size);
  }
  return [...totals.entries()]
    .map(([key, item]) => ({ key, label: item.label, size: item.size, color: colorFor(key) }))
    .filter((segment) => segment.size > 0)
    .sort((a, b) => b.size - a.size);
}

/** 可回收空间所属类别：回收站、各类缓存与无法识别的残留. */
const RECLAIMABLE_KEYS = new Set([
  'trash',
  'thumbnails',
  'wd14',
  'train_cache',
  'crop_meta',
  'video_cache',
  'other',
]);

/**
 * 计算数据集的可回收占用.
 *
 * Args:
 *   dataset (DatasetStorage): 数据集统计。
 *
 * Returns:
 *   number: 回收站与各类缓存字节数之和。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 概览与数据集行。
 */
function reclaimableOf(dataset: DatasetStorage): number {
  return dataset.categories
    .filter((category) => RECLAIMABLE_KEYS.has(category.key))
    .reduce((sum, category) => sum + category.size, 0);
}

/**
 * 全局存储管理页：概览、用途构成排行、按数据集或按类别展开明细.
 *
 * 页面初始化时重连未结束的扫描任务，否则自动提交一次扫描；扫描经长任务
 * 编排，结果由 SSE 终态快照携带。
 *
 * Returns:
 *   JSX.Element: 存储管理页面。
 *
 * Callers:
 *   - `frontend/src/main.tsx` 路由 `/storage` 挂载。
 */
export function StoragePage() {
  const [report, setReport] = useState<StorageReport | null>(null);
  const [mode, setMode] = useState<GroupMode>('dataset');
  const [expanded, setExpanded] = useState<string | null>(null);
  const [scanning, setScanning] = useState(false);
  const [progress, setProgress] = useState<ScanProgress>({ done: 0, total: 0, message: '' });
  const { message, notify } = useNotifier();
  const closeRef = useRef<(() => void) | null>(null);

  const watch = useCallback(
    (jobId: string) => {
      closeRef.current?.();
      setScanning(true);
      closeRef.current = api.watchJob<StorageReport>(jobId, (snapshot) => {
        setProgress({
          done: snapshot.done ?? 0,
          total: snapshot.total ?? 0,
          message: snapshot.message ?? '',
        });
        if (snapshot.status === 'done') {
          if (snapshot.result) setReport(snapshot.result);
          setScanning(false);
        } else if (snapshot.status === 'error') {
          notify(snapshot.message || '存储扫描失败');
          setScanning(false);
        } else if (snapshot.status === 'cancelled') {
          setScanning(false);
        }
      });
    },
    [notify],
  );

  const scan = useCallback(async () => {
    setScanning(true);
    setProgress({ done: 0, total: 0, message: '正在提交扫描…' });
    try {
      watch(await startStorageScan());
    } catch (error) {
      notify(errorMessage(error));
      setScanning(false);
    }
  }, [notify, watch]);

  useEffect(() => {
    document.title = '存储 · ZhaoLora 标注工具';
    let cancelled = false;
    (async () => {
      try {
        const active = await findActiveStorageScan();
        if (cancelled) return;
        if (active?.job_id) watch(active.job_id);
        else await scan();
      } catch (error) {
        if (!cancelled) notify(errorMessage(error));
      }
    })();
    return () => {
      cancelled = true;
      closeRef.current?.();
    };
  }, [notify, scan, watch]);

  const composition = useMemo(() => (report ? buildComposition(report) : []), [report]);
  const categoryGroups = useMemo(() => (report ? buildCategoryGroups(report) : []), [report]);
  const donutSegments = useMemo(() => {
    const head = composition.slice(0, 7);
    const restSize = composition
      .slice(7)
      .reduce((sum, segment) => sum + segment.size, 0);
    return restSize > 0
      ? [...head, { key: 'rest', label: '其余类别', size: restSize, color: '#334155' }]
      : head;
  }, [composition]);
  const treemapItems = useMemo<TreemapItem[]>(() => {
    if (!report) return [];
    if (mode === 'dataset') {
      return report.datasets.map((dataset, index) => {
        const dominant = [...dataset.categories].sort((a, b) => b.size - a.size)[0];
        return {
          key: dataset.name,
          label: dataset.name,
          size: dataset.total,
          color: colorFor(dominant?.key ?? 'other'),
          rowId: `storage-row-dataset-${index}`,
          expandKey: `dataset:${dataset.name}`,
        };
      });
    }
    return categoryGroups.map((group, index) => ({
      key: group.key,
      label: group.label,
      size: group.size,
      color: colorFor(group.key),
      rowId: `storage-row-category-${index}`,
      expandKey: `category:${group.key}`,
    }));
  }, [report, mode, categoryGroups]);
  const treemapVisible = useMemo(
    () => aggregateTreemap(treemapItems, 0.008, 18),
    [treemapItems],
  );

  const selectTreemapItem = useCallback((item: TreemapItem) => {
    if (item.aggregate) return;
    setExpanded(item.expandKey);
    requestAnimationFrame(() => {
      document
        .getElementById(item.rowId)
        ?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    });
  }, []);
  const reclaimable = useMemo(() => {
    if (!report) return 0;
    const datasetTotal = report.datasets.reduce((sum, dataset) => sum + reclaimableOf(dataset), 0);
    const rootTotal = report.reserved
      .filter((category) => ['cache', 'logs', 'other'].includes(category.key))
      .reduce((sum, category) => sum + category.size, 0);
    return datasetTotal + rootTotal;
  }, [report]);
  const rootTotal = useMemo(
    () => (report ? report.reserved.reduce((sum, category) => sum + category.size, 0) : 0),
    [report],
  );
  const unregistered = report?.datasets.filter((dataset) => !dataset.registered).length ?? 0;
  const pct = progress.total > 0 ? Math.round((progress.done / progress.total) * 100) : 0;

  const toggle = (key: string) => setExpanded((current) => (current === key ? null : key));

  const statusText = scanning
    ? progress.total > 0
      ? `${progress.message || '正在统计'} ${progress.done}/${progress.total}`
      : progress.message || '正在统计…'
    : report
      ? `统计于 ${new Date(report.scanned_at * 1000).toLocaleString('zh-CN')}`
      : '未统计';

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-background text-foreground">
      <NavBar>
        <NavLink href="/">首页</NavLink>
        <NavLink href="/storage" active>
          存储
        </NavLink>
        <div className="ml-auto flex items-center gap-2 px-2">
          <span className="text-xs text-muted-foreground">{statusText}</span>
          <Button variant="primary" size="sm" disabled={scanning} onClick={scan}>
            {scanning ? '统计中…' : report ? '重新扫描' : '开始统计'}
          </Button>
        </div>
      </NavBar>
      {scanning ? (
        <div className="h-0.5 shrink-0 bg-border">
          <div className="h-full bg-primary transition-all" style={{ width: `${pct}%` }} />
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-[1100px] flex-col gap-5 p-4">
          {!report ? (
            <div className="py-16 text-center text-sm text-muted-foreground">
              {scanning ? '正在统计存储占用…' : '暂无统计数据'}
            </div>
          ) : (
            <>
              <div className="rounded-md border border-border bg-[#0f1729] px-4 py-3">
                <div className="flex flex-wrap items-end gap-x-8 gap-y-3">
                  <Stat label="总占用" value={formatSize(report.total)} />
                  <Stat label="可清理" value={formatSize(reclaimable)} hint="回收站/缓存/日志" />
                  <Stat
                    label="数据集"
                    value={String(report.datasets.length)}
                    hint={unregistered ? `${unregistered} 个未登记` : '全部已登记'}
                  />
                  <Stat label="文件" value={report.files.toLocaleString('zh-CN')} />
                  <Stat label="任务根" value={formatSize(rootTotal)} hint="归档/日志/缓存" />
                </div>
                <div className="mt-2 truncate text-[11px] text-muted-foreground" title={report.root}>
                  {report.root}
                </div>
              </div>

              <section>
                <div className="mb-2 flex items-baseline justify-between">
                  <h2 className="text-sm font-medium">全局构成</h2>
                  <span className="text-xs text-muted-foreground">
                    环形图取容量前 7 类，其余合并；右侧列出全部类别
                  </span>
                </div>
                <div className="grid items-center gap-4 rounded-md border border-border bg-[#0f1729] p-3 lg:grid-cols-[180px_1fr]">
                  <Donut segments={donutSegments} total={report.total} />
                  <div className="grid grid-cols-1 gap-x-8 sm:grid-cols-2">
                    {composition.map((segment) => (
                      <CompositionRow key={segment.key} segment={segment} total={report.total} />
                    ))}
                  </div>
                </div>
              </section>

              <section>
                <div className="mb-2 flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-medium">分布</h2>
                  <span className="text-xs text-muted-foreground">
                    面积表示占用，点击块定位到明细行
                  </span>
                  <div className="ml-auto flex items-center gap-1">
                    <Button
                      size="sm"
                      variant={mode === 'dataset' ? 'primary' : 'default'}
                      onClick={() => {
                        setMode('dataset');
                        setExpanded(null);
                      }}
                    >
                      按数据集
                    </Button>
                    <Button
                      size="sm"
                      variant={mode === 'category' ? 'primary' : 'default'}
                      onClick={() => {
                        setMode('category');
                        setExpanded(null);
                      }}
                    >
                      按类别
                    </Button>
                  </div>
                </div>
                <Treemap
                  items={treemapVisible}
                  total={report.total}
                  activeKey={expanded}
                  onSelect={selectTreemapItem}
                />
              </section>

              <section>
                <div className="mb-2 flex items-baseline justify-between">
                  <h2 className="text-sm font-medium">
                    {mode === 'dataset' ? '数据集明细' : '用途明细'}
                  </h2>
                  <span className="text-xs text-muted-foreground">点击行展开</span>
                </div>

                <div className="overflow-hidden rounded-md border border-border">
                  <div className="flex items-center gap-3 border-b border-border bg-[#0f1729] px-3 py-1.5 text-[11px] text-muted-foreground">
                    <span className="w-3 shrink-0" />
                    <span className={`${NAME_COL} shrink-0`}>
                      {mode === 'dataset' ? '数据集' : '类别'}
                    </span>
                    <span className="flex-1" />
                    <span className={`${SIZE_COL} shrink-0 text-right`}>容量</span>
                    <span className={`${META_COL} shrink-0 text-right`}>
                      {mode === 'dataset' ? '文件' : '占比'}
                    </span>
                  </div>

                  {mode === 'dataset'
                    ? report.datasets.map((dataset, index) => {
                        const key = `dataset:${dataset.name}`;
                        const open = expanded === key;
                        const reclaim = reclaimableOf(dataset);
                        const segments: Segment[] = dataset.categories
                          .filter((category) => category.size > 0)
                          .map((category) => ({
                            key: category.key,
                            label: category.label,
                            size: category.size,
                            color: colorFor(category.key),
                          }));
                        return (
                          <div
                            key={dataset.name}
                            id={`storage-row-dataset-${index}`}
                            className="border-b border-border last:border-b-0"
                          >
                            <button
                              className="flex w-full items-center gap-3 px-3 py-2 text-left hover:bg-accent/40"
                              aria-expanded={open}
                              onClick={() => toggle(key)}
                            >
                              <span className="w-3 shrink-0 text-xs text-muted-foreground">
                                {open ? '▾' : '▸'}
                              </span>
                              <span className={`${NAME_COL} shrink-0 truncate text-sm`} title={dataset.name}>
                                {dataset.name}
                              </span>
                              {!dataset.registered ? (
                                <span className="shrink-0 rounded border border-[#5a4a2a] px-1 text-[10px] text-[#d8b45a]">
                                  未登记
                                </span>
                              ) : null}
                              {reclaim > 0 ? (
                                <span className="shrink-0 text-[11px] tabular-nums text-[#d8b45a]">
                                  可清理 {formatSize(reclaim)}
                                </span>
                              ) : null}
                              <div className="min-w-[6rem] flex-1">
                                <ShareBar segments={segments} total={dataset.total} />
                              </div>
                              <span className={`${SIZE_COL} shrink-0 text-right text-xs tabular-nums`}>
                                {formatSize(dataset.total)}
                              </span>
                              <span
                                className={`${META_COL} shrink-0 text-right text-xs tabular-nums text-muted-foreground`}
                              >
                                {dataset.files}
                              </span>
                            </button>
                            {open ? <DatasetDetail dataset={dataset} /> : null}
                          </div>
                        );
                      })
                    : categoryGroups.map((group, index) => {
                        const key = `category:${group.key}`;
                        const open = expanded === key;
                        const color = colorFor(group.key);
                        return (
                          <div
                            key={group.key}
                            id={`storage-row-category-${index}`}
                            className="border-b border-border last:border-b-0"
                          >
                            <button
                              className="flex w-full items-center gap-3 px-3 py-2 text-left hover:bg-accent/40"
                              aria-expanded={open}
                              onClick={() => toggle(key)}
                            >
                              <span className="w-3 shrink-0 text-xs text-muted-foreground">
                                {open ? '▾' : '▸'}
                              </span>
                              <span
                                className="h-2.5 w-2.5 shrink-0 rounded-sm"
                                style={{ backgroundColor: color }}
                              />
                              <span className={`${NAME_COL} shrink-0 truncate text-sm`} title={group.label}>
                                {group.label}
                              </span>
                              <span className="flex-1" />
                              <span className={`${SIZE_COL} shrink-0 text-right text-xs tabular-nums`}>
                                {formatSize(group.size)}
                              </span>
                              <span
                                className={`${META_COL} shrink-0 text-right text-xs tabular-nums text-muted-foreground`}
                              >
                                {share(group.size, report.total)}
                              </span>
                            </button>
                            {open ? (
                              <div className="flex flex-col gap-0.5 pb-2 pl-6 pr-3">
                                {group.datasets.map((item) => (
                                  <div
                                    key={item.name}
                                    className="flex items-center gap-3 text-[11px] text-muted-foreground"
                                  >
                                    <span className="w-[10.5rem] shrink-0 truncate pl-6" title={item.name}>
                                      {item.name}
                                    </span>
                                    <span className="flex-1" />
                                    <span className={`${SIZE_COL} shrink-0 text-right tabular-nums`}>
                                      {formatSize(item.size)}
                                    </span>
                                    <span className={`${META_COL} shrink-0 text-right tabular-nums`}>
                                      {share(item.size, group.size)}
                                    </span>
                                  </div>
                                ))}
                              </div>
                            ) : null}
                          </div>
                        );
                      })}
                </div>
              </section>
            </>
          )}
        </div>
      </div>
      <Toast message={message} />
    </div>
  );
}
