import { useEffect, useRef } from 'react';
import * as echarts from 'echarts/core';
import { PieChart, TreemapChart } from 'echarts/charts';
import { TitleComponent, TooltipComponent } from 'echarts/components';
import { LabelLayout } from 'echarts/features';
import { CanvasRenderer } from 'echarts/renderers';
import type { EChartsType } from 'echarts/core';
import type { EChartsOption } from 'echarts';

echarts.use([
  PieChart,
  TreemapChart,
  TitleComponent,
  TooltipComponent,
  LabelLayout,
  CanvasRenderer,
]);

/** 图表点击事件中页面关心的字段. */
export interface ChartClickEvent {
  name?: string;
  value?: unknown;
}

/**
 * ECharts 容器：负责初始化、尺寸自适应、配置更新与销毁.
 *
 * 仅注册饼图、矩形树图与提示框等必要模块，避免整包引入。
 *
 * Args:
 *   option (EChartsOption): 图表配置。
 *   height (number | undefined): 容器高度，单位像素。
 *   onClick (function | undefined): 图元点击回调。
 *   className (string | undefined): 附加类名。
 *
 * Returns:
 *   JSX.Element: 图表容器节点。
 *
 * Callers:
 *   - `pages/storage/StoragePage.tsx` 全局构成与分布区。
 */
export function Chart({
  option,
  height = 280,
  onClick,
  className,
}: {
  option: EChartsOption;
  height?: number;
  onClick?: (event: ChartClickEvent) => void;
  className?: string;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<EChartsType | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const chart = echarts.init(host);
    chartRef.current = chart;
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(host);
    return () => {
      observer.disconnect();
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    chartRef.current?.setOption(option, true);
  }, [option]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const handler = (params: unknown) => onClick?.(params as ChartClickEvent);
    chart.off('click');
    if (onClick) chart.on('click', handler);
    return () => {
      chart.off('click', handler);
    };
  }, [onClick]);

  return <div ref={hostRef} className={className} style={{ height }} />;
}
