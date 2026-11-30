"use client";

import React, { useEffect, useRef } from "react";
import { AreaSeries, ColorType, createChart, type UTCTimestamp } from "lightweight-charts";

interface IntradayChartProps {
  data: Array<{ time: number; value: number }>;
  isPositive: boolean;
}

export function IntradayChart({ data, isPositive }: IntradayChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !data || data.length === 0) return;

    const lineColor = isPositive ? "#DC2626" : "#059669";
    const topColor = isPositive ? "rgba(220, 38, 38, 0.16)" : "rgba(5, 150, 105, 0.16)";
    const bottomColor = isPositive ? "rgba(220, 38, 38, 0.01)" : "rgba(5, 150, 105, 0.01)";

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#FFFFFF" },
        textColor: "#6B7280",
        fontFamily: "JetBrains Mono, ui-monospace, monospace",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "#F3F4F6" },
        horzLines: { color: "#F3F4F6" },
      },
      rightPriceScale: {
        borderColor: "#E5E7EB",
      },
      timeScale: {
        borderColor: "#E5E7EB",
        timeVisible: true,
        secondsVisible: false,
      },
      width: el.clientWidth,
      height: 190,
      crosshair: {
        vertLine: { color: "#9CA3AF", width: 1, style: 3 },
        horzLine: { color: "#9CA3AF", width: 1, style: 3 },
      },
    });

    const series = chart.addSeries(AreaSeries, {
      lineColor,
      topColor,
      bottomColor,
      lineWidth: 2,
    });

    series.setData(
      data.map((pt) => ({
        time: pt.time as UTCTimestamp,
        value: pt.value,
      }))
    );
    chart.timeScale().fitContent();

    const observer = new ResizeObserver(() => {
      if (el) {
        chart.applyOptions({ width: el.clientWidth });
      }
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      chart.remove();
    };
  }, [data, isPositive]);

  if (!data || data.length === 0) {
    return (
      <div className="h-[190px] flex items-center justify-center text-xs text-slate-400 bg-slate-50 rounded-lg border border-dashed border-slate-200">
        —（分时走势数据获取失败）
      </div>
    );
  }

  return <div ref={containerRef} className="w-full h-[190px]" />;
}
