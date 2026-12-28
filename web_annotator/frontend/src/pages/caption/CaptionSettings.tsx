import { useMemo, useState } from 'react';
import type { CaptionDirsData, CaptionGroup, CaptionRule, CaptionSettings } from '@/lib/types';
import { Button } from '@/components/ui/button';
import { Input, Select } from '@/components/ui/input';
import { Checkbox } from '@/components/ui/controls';
import { Dialog } from '@/components/ui/dialog';

const MODE_LABELS: Record<string, string> = { coarse: '粗略', detailed: '详细' };

function templateVars(source: string): string[] {
  return Array.from(source.matchAll(/\{\{\s*(\w+)\s*\}\}/g)).map((match) => match[1]);
}

function fillTemplate(source: string, values: Record<string, string>): string {
  return source.replace(/\{\{\s*(\w+)\s*\}\}/g, (_, name: string) => values[name] ?? '');
}

/**
 * 描述设置对话框: 编辑描述模式、WD14 注入、预设提示词与随机抽取组, 确认后提交描述任务.
 *
 * Args:
 *   open (boolean): 是否打开.
 *   data (CaptionDirsData | null): 描述模式与提示词模板.
 *   value (CaptionSettings): 当前描述设置.
 *   onChange ((settings: CaptionSettings) => void): 设置变更回调, 同步页面当前设置.
 *   onClose (() => void): 关闭回调.
 *   onStart ((settings: CaptionSettings) => Promise<void>): 开始回调, 提交描述任务.
 *
 * Returns:
 *   JSX.Element: 模态对话框.
 *
 * Callers:
 *   - `frontend/src/pages/caption/CaptionPage.tsx:CaptionPage`
 */
export function CaptionSettingsDialog({
  open,
  data,
  value,
  onChange,
  onClose,
  onStart,
}: {
  open: boolean;
  data: CaptionDirsData | null;
  value: CaptionSettings;
  onChange: (settings: CaptionSettings) => void;
  onClose: () => void;
  onStart: (settings: CaptionSettings) => Promise<void>;
}) {
  const [template, setTemplate] = useState('');
  const [vars, setVars] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);

  const templateSource = useMemo(
    () => data?.rule_templates.find((item) => item.label === template)?.text ?? '',
    [data, template],
  );
  const varNames = useMemo(() => templateVars(templateSource), [templateSource]);

  const patch = (next: Partial<CaptionSettings>) => onChange({ ...value, ...next });
  const setInject = (next: Partial<CaptionSettings['inject']>) =>
    onChange({ ...value, inject: { ...value.inject, ...next } });

  const addRule = () => {
    patch({ rules: [...value.rules, { text: '', pattern: '' }] });
  };
  const removeRule = (index: number) => {
    patch({ rules: value.rules.filter((_, i) => i !== index) });
  };
  const updateRule = (index: number, next: Partial<CaptionRule>) => {
    patch({ rules: value.rules.map((rule, i) => (i === index ? { ...rule, ...next } : rule)) });
  };

  const addGroup = () => {
    patch({ groups: [...value.groups, { pattern: '', exclusive: true, items: [{ text: '', weight: 1 }] }] });
  };
  const removeGroup = (index: number) => {
    patch({ groups: value.groups.filter((_, i) => i !== index) });
  };
  const updateGroup = (index: number, next: Partial<CaptionGroup>) => {
    patch({ groups: value.groups.map((group, i) => (i === index ? { ...group, ...next } : group)) });
  };

  const applyTemplate = () => {
    if (!templateSource) return;
    patch({ rules: [...value.rules, { pattern: '', text: fillTemplate(templateSource, vars) }] });
    setVars({});
  };

  const addLanguageSample = () => {
    patch({
      groups: [
        ...value.groups,
        {
          pattern: '',
          exclusive: true,
          items: [
            { text: 'Using English', weight: 1 },
            { text: '使用中文', weight: 1 },
          ],
        },
      ],
    });
  };

  /**
   * 提交描述任务; 提交期间禁用操作按钮, 结束后恢复.
   *
   * Args:
   *   无.
   *
   * Returns:
   *   Promise<void>: 提交完成.
   *
   * Callers:
   *   - 对话框「开始」按钮.
   */
  const handleStart = async () => {
    if (submitting) return;
    setSubmitting(true);
    try {
      await onStart(value);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !submitting) onClose();
      }}
      title="描述设置"
      className="max-w-4xl"
      footer={
        <>
          <Button variant="primary" disabled={submitting} onClick={() => void handleStart()}>
            开始
          </Button>
          <Button disabled={submitting} onClick={onClose}>
            关闭
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4 text-xs text-muted-foreground">
        <section className="flex flex-wrap items-center gap-3">
          <span className="shrink-0 text-foreground">描述模式</span>
          {(data?.modes ?? ['coarse', 'detailed']).map((mode) => (
            <label key={mode} className="flex items-center gap-1.5">
              <Checkbox
                checked={value.modes.includes(mode)}
                onCheckedChange={(checked) =>
                  patch({
                    modes: checked
                      ? [...value.modes, mode]
                      : value.modes.filter((item) => item !== mode),
                  })
                }
              />
              {MODE_LABELS[mode] || mode}
            </label>
          ))}
          <span>写入 captions.json 时按此顺序排列</span>
        </section>

        <section className="flex flex-wrap items-center gap-3 border-t border-border pt-3">
          <span className="shrink-0 text-foreground">WD14 注入</span>
          <label className="flex items-center gap-1.5">
            <Checkbox
              checked={!!value.inject.general}
              onCheckedChange={(checked) => setInject({ general: checked })}
            />
            通用
          </label>
          <Input
            type="number"
            min={0}
            max={1}
            step={0.05}
            className="w-16"
            value={value.inject.general_threshold ?? ''}
            disabled={!value.inject.general}
            onChange={(event) => setInject({ general_threshold: event.target.value })}
          />
          <label className="flex items-center gap-1.5">
            <Checkbox
              checked={!!value.inject.character}
              onCheckedChange={(checked) => setInject({ character: checked })}
            />
            角色
          </label>
          <Input
            type="number"
            min={0}
            max={1}
            step={0.05}
            className="w-16"
            value={value.inject.character_threshold ?? ''}
            disabled={!value.inject.character}
            onChange={(event) => setInject({ character_threshold: event.target.value })}
          />
          <label className="flex items-center gap-1.5">
            <Checkbox
              checked={!!value.inject.nsfw}
              onCheckedChange={(checked) => setInject({ nsfw: checked })}
            />
            NSFW 增强
          </label>
          <Input
            type="number"
            min={0}
            max={1}
            step={0.05}
            className="w-16"
            value={value.inject.nsfw_threshold ?? ''}
            disabled={!value.inject.nsfw}
            onChange={(event) => setInject({ nsfw_threshold: event.target.value })}
          />
        </section>

        <section className="flex flex-wrap items-center gap-3 border-t border-border pt-3">
          <span className="shrink-0 text-foreground">已有描述</span>
          <label className="flex items-center gap-1.5">
            <Checkbox
              checked={value.force}
              onCheckedChange={(checked) => patch({ force: checked })}
            />
            清空已有描述后重新标注
          </label>
        </section>

        <section className="flex flex-col gap-2 border-t border-border pt-3">
          <div className="flex items-center justify-between">
            <span className="text-foreground">提示词条目</span>
            <Button size="sm" onClick={addRule}>
              添加条目
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Select
              value={template}
              onChange={(event) => {
                setTemplate(event.target.value);
                setVars({});
              }}
              className="w-56"
            >
              <option value="">选择模板</option>
              {data?.rule_templates.map((item) => (
                <option key={item.label} value={item.label}>
                  {item.label}
                </option>
              ))}
            </Select>
            {varNames.map((name) => (
              <Input
                key={name}
                className="w-32"
                placeholder={name}
                value={vars[name] ?? ''}
                onChange={(event) => setVars({ ...vars, [name]: event.target.value })}
              />
            ))}
            <Button size="sm" disabled={!templateSource} onClick={applyTemplate}>
              套用
            </Button>
          </div>
          <div className="flex flex-col gap-1.5">
            {value.rules.map((rule, index) => (
              <div key={index} className="flex items-center gap-2">
                <Input
                  className="w-48"
                  placeholder="匹配标签，如 *tail*"
                  value={rule.pattern}
                  onChange={(event) => updateRule(index, { pattern: event.target.value })}
                />
                <Input
                  className="flex-1"
                  placeholder="提示词内容"
                  value={rule.text}
                  onChange={(event) => updateRule(index, { text: event.target.value })}
                />
                <Button size="sm" variant="ghost" onClick={() => removeRule(index)}>
                  ✕
                </Button>
              </div>
            ))}
          </div>
        </section>

        <section className="flex flex-col gap-2 border-t border-border pt-3">
          <div className="flex items-center justify-between">
            <span className="text-foreground">随机抽取组</span>
            <div className="flex gap-2">
              <Button size="sm" onClick={addLanguageSample}>
                语言样例
              </Button>
              <Button size="sm" onClick={addGroup}>
                添加组
              </Button>
            </div>
          </div>
          {value.groups.map((group, groupIndex) => (
            <div key={groupIndex} className="flex flex-col gap-1.5 rounded border border-border p-2">
              <div className="flex items-center gap-2">
                <Input
                  className="flex-1"
                  placeholder="匹配标签，如 *tail*"
                  value={group.pattern}
                  onChange={(event) => updateGroup(groupIndex, { pattern: event.target.value })}
                />
                <label className="flex items-center gap-1.5">
                  <Checkbox
                    checked={group.exclusive}
                    onCheckedChange={(checked) => updateGroup(groupIndex, { exclusive: checked })}
                  />
                  互斥
                </label>
                <Button size="sm" variant="ghost" onClick={() => removeGroup(groupIndex)}>
                  ✕
                </Button>
              </div>
              {group.items.map((item, itemIndex) => (
                <div key={itemIndex} className="flex items-center gap-2 pl-4">
                  <Input
                    className="flex-1"
                    placeholder="候选提示词"
                    value={item.text}
                    onChange={(event) =>
                      updateGroup(groupIndex, {
                        items: group.items.map((entry, i) =>
                          i === itemIndex ? { ...entry, text: event.target.value } : entry,
                        ),
                      })
                    }
                  />
                  <Input
                    type="number"
                    min={0}
                    step={0.1}
                    className="w-20"
                    value={item.weight}
                    onChange={(event) =>
                      updateGroup(groupIndex, {
                        items: group.items.map((entry, i) =>
                          i === itemIndex ? { ...entry, weight: Number(event.target.value) } : entry,
                        ),
                      })
                    }
                  />
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      updateGroup(groupIndex, {
                        items: group.items.filter((_, i) => i !== itemIndex),
                      })
                    }
                  >
                    ✕
                  </Button>
                </div>
              ))}
              <Button
                size="sm"
                variant="ghost"
                onClick={() => updateGroup(groupIndex, { items: [...group.items, { text: '', weight: 1 }] })}
              >
                + 候选
              </Button>
            </div>
          ))}
        </section>
      </div>
    </Dialog>
  );
}
