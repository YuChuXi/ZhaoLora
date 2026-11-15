import { cn } from '@/lib/utils';
import { Checkbox } from './controls';
import { Select } from './input';
import type { ImageSortConfig, ImageSortKey } from '@/lib/sort';

/**
 * 图片编辑页共用的排序控件: 排序键下拉与未标注前置开关.
 *
 * Args:
 *   config (ImageSortConfig): 当前排序配置.
 *   options (Array<{ value: ImageSortKey; label: string }>): 排序键选项.
 *   onChange (function): 配置变更回调.
 *
 * Returns:
 *   JSX.Element: 两个并排的标签控件.
 *
 * Callers:
 *   - `pages/crop/CropPage.tsx:CropPage`
 *   - `pages/paint/PaintPage.tsx:PaintPage`
 */
export function ImageSortControls({
  config,
  options,
  onChange,
}: {
  config: ImageSortConfig;
  options: Array<{ value: ImageSortKey; label: string }>;
  onChange: (next: ImageSortConfig) => void;
}) {
  return (
    <>
      <label className={cn('flex items-center gap-1.5 text-xs text-muted-foreground')}>
        排序
        <Select
          value={config.key}
          onChange={(event) => onChange({ ...config, key: event.target.value as ImageSortKey })}
        >
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>
      </label>
      <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Checkbox
          checked={config.pendingFirst}
          onCheckedChange={(checked) => onChange({ ...config, pendingFirst: checked === true })}
        />
        未标注前置
      </label>
    </>
  );
}
