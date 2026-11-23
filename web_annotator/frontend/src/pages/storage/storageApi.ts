import { request } from '@/lib/api';

/** 类别内部的构成明细，如图像目录下的各工作子目录. */
export interface StorageItem {
  name: string;
  size: number;
  files: number;
}

/** 单个存储类别的占用. */
export interface StorageCategory {
  key: string;
  label: string;
  group: string;
  size: number;
  files: number;
  items: StorageItem[];
}

/** 单个数据集的存储占用与类别构成. */
export interface DatasetStorage {
  name: string;
  registered: boolean;
  total: number;
  files: number;
  categories: StorageCategory[];
}

/** 任务根与全部数据集的存储统计结果. */
export interface StorageReport {
  root: string;
  total: number;
  files: number;
  scanned_at: number;
  datasets: DatasetStorage[];
  reserved: StorageCategory[];
}

/** 存储扫描长任务的活跃快照. */
export interface StorageJobSnapshot {
  job_id?: string;
  status?: string;
  done?: number;
  total?: number;
  message?: string;
  current?: string;
}

/**
 * 提交全局存储扫描长任务.
 *
 * Returns:
 *   Promise<string>: 任务 ID，供 SSE 订阅进度与结果。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx:scan`
 */
export async function startStorageScan(): Promise<string> {
  const data = await request<{ job_id: string }>('/api/storage/scan', { method: 'POST' });
  return data.job_id;
}

/**
 * 查询未结束的存储扫描任务，供页面刷新后重连.
 *
 * Returns:
 *   Promise<StorageJobSnapshot | null>: 活跃任务快照；无任务时为 null。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 初始化。
 */
export async function findActiveStorageScan(): Promise<StorageJobSnapshot | null> {
  const snapshot = await request<StorageJobSnapshot>('/api/jobs/active?kind=storage');
  if (!snapshot.job_id || snapshot.status === 'idle') return null;
  return snapshot;
}
