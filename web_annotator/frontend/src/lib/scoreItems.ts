import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import type { ScoreItem } from './types';

/**
 * 读取数据集评分项, 供排序下拉与角标使用.
 *
 * 只在挂载时请求一次; 错误经回调交给页面提示.
 *
 * Args:
 *   onError (function): 请求失败时的提示回调.
 *
 * Returns:
 *   ScoreItem[]: 数据集定义的评分项; 未加载完成时为空数组.
 *
 * Callers:
 *   - `pages/crop/CropPage.tsx:CropPage`
 *   - `pages/paint/PaintPage.tsx:PaintPage`
 */
export function useScoreItems(onError: (message: string) => void): ScoreItem[] {
  const [items, setItems] = useState<ScoreItem[]>([]);
  const handler = useRef(onError);
  handler.current = onError;

  useEffect(() => {
    let open = true;
    api
      .scoreItems()
      .then((result) => {
        if (open) setItems(result.items);
      })
      .catch((error) => {
        if (open) handler.current(error instanceof Error ? error.message : String(error));
      });
    return () => {
      open = false;
    };
  }, []);

  return items;
}
