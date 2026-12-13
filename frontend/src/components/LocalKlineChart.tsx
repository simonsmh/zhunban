"use client";

import React, { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, RotateCcw, ZoomIn, ZoomOut } from "lucide-react";
import { api } from "@/lib/api";
import type { KlineBar, KlineResponse } from "@/lib/types";
import { chartMinutes } from "@/lib/quote-series";

interface LocalKlineChartProps {
  code: string;
  title?: string;
  isIndex?: boolean;
  scenarioKey?: string;
  observedAt?: string;
  marketDay?: string;
  defaultPeriod?: "intraday" | "day";
  height?: number;
  limitUpPrice?: number | null;
  intradaySnapshot?: KlineResponse;
  waitForIntradaySnapshot?: boolean;
}

const SOURCE_TEXT: Record<string, string> = {
  fuyao_kline: "扶摇日K",
  eastmoney_kline: "东方财富日K",
  tencent_kline: "腾讯日K",
  eastmoney_intraday: "东方财富分时",
  tencent_intraday: "腾讯分时",
  server_snapshot: "服务端快照",
  missing: "数据缺失",
};

function plotBounds(width: number) {
  // Leave room for a 5-digit index, its decimals and the axis inset on narrow screens.
  const padL = 8;
  return { padL, plotW: Math.max(40, width - padL - 60) };
}

function lastSample(data: KlineResponse) {
  return (data.trade_date ?? "") + (data.intraday.at(-1)?.time ?? "");
}

type ChartResult = { key: string; data: KlineResponse | null; delayed: boolean };

function updateSeries(prior: ChartResult | null, key: string, next: KlineResponse | null): ChartResult {
  if (prior?.key === key && prior.data?.status === "OK" &&
      (next?.status !== "OK" || lastSample(next) < lastSample(prior.data))) {
    return { ...prior, delayed: true };
  }
  return { key, data: next, delayed: false };
}

export function LocalKlineChart({
  code,
  title,
  isIndex = false,
  scenarioKey = "",
  observedAt = "",
  marketDay = "",
  defaultPeriod = "intraday",
  height = 240,
  limitUpPrice = null,
  intradaySnapshot,
  waitForIntradaySnapshot = false,
}: LocalKlineChartProps) {
  const [period, setPeriod] = useState<"intraday" | "day">(defaultPeriod);
  const [result, setResult] = useState<ChartResult | null>(null);
  const [cursor, setCursor] = useState<{ key: string; stamp: string } | null>(null);
  const [retry, setRetry] = useState(0);
  const [earlyKey, setEarlyKey] = useState("");
  const [visibleCount, setVisibleCount] = useState<number>(48);
  const [panOffset, setPanOffset] = useState<number>(0);
  const requestKey = `${scenarioKey}:${code}:${period}:${isIndex}`;
  const snapshot = period === "intraday" ? intradaySnapshot : undefined;
  const needsRequest = !snapshot && !(period === "intraday" && waitForIntradaySnapshot);
  const payload = snapshot ?? (result?.key === requestKey ? result.data : null);
  const loading = !snapshot && result?.key !== requestKey;

  const marker = observedAt.slice(0, period === "intraday" ? 16 : 15);
  const delayed = Boolean(payload?.status === "OK" && (
    (!snapshot && result?.delayed) || (marketDay && payload.trade_date && payload.trade_date < marketDay)
  ));

  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragRef = useRef({
    pointer: -1,
    startX: 0,
    startOffset: 0,
  });

  // Use the feed's exchange timestamp as a clock. No foreground polling timers,
  // requests for offscreen watchlist charts, or fetches for a complete WS snapshot.
  useEffect(() => {
    const target = wrapperRef.current;
    if (!needsRequest || !target) return;
    let cancelled = false;
    let inView = false;
    let pending = false;
    async function load() {
      if (cancelled || !inView || document.hidden || pending) return;
      pending = true;
      try {
        const res = await api.getMarketKline(code, period, isIndex, 90, scenarioKey);
        if (!cancelled) setResult(prior => updateSeries(prior, requestKey, res));
      } catch {
        if (!cancelled) setResult(prior => updateSeries(prior, requestKey, null));
      } finally {
        pending = false;
      }
    }
    const observer = new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      if (inView) void load();
    }, { rootMargin: "160px" });
    observer.observe(target);
    document.addEventListener("visibilitychange", load);
    return () => {
      cancelled = true;
      observer.disconnect();
      document.removeEventListener("visibilitychange", load);
    };
  }, [code, period, isIndex, scenarioKey, needsRequest, requestKey, marker, retry]);

  const allBars: KlineBar[] = useMemo(() => payload?.bars ?? [], [payload]);
  const minutes = useMemo(() => chartMinutes(payload?.intraday ?? [], isIndex), [isIndex, payload]);
  const dayKey = requestKey + (payload?.trade_date ?? "");
  const early = minutes.early.length > 0 && (!minutes.trading.length || earlyKey === dayKey);
  const allIntraday = early ? minutes.early : minutes.trading;

  const visibleBars = useMemo(() => {
    if (allBars.length === 0) return [];
    const count = Math.min(allBars.length, Math.max(16, visibleCount));
    const maxOffset = Math.max(0, allBars.length - count);
    const clampedOffset = Math.min(maxOffset, Math.max(0, panOffset));
    const end = allBars.length - clampedOffset;
    const start = Math.max(0, end - count);
    return allBars.slice(start, end);
  }, [allBars, visibleCount, panOffset]);

  const size = period === "intraday" ? allIntraday.length : visibleBars.length;
  const cursorKey = requestKey + (period === "intraday" ? payload?.trade_date ?? "" : "");
  // Find the same candle after a feed update, even when providers include different auction minutes.
  const selected = cursor?.key !== cursorKey ? -1 : period === "intraday"
    ? allIntraday.findIndex(pt => pt.time === cursor.stamp)
    : visibleBars.findIndex(bar => bar.date === cursor.stamp);
  const hoverIdx = selected >= 0 ? selected : null;
  const at = hoverIdx ?? Math.max(0, size - 1);
  const activeBar = period === "day" ? visibleBars[at] : null;
  const activeIntraday = period === "intraday" ? allIntraday[at] : null;
  const average = isIndex ? "时均" : "均";
  const valueText = activeIntraday
    ? `${payload?.trade_date ?? ""} ${activeIntraday.time}，价 ${activeIntraday.price.toFixed(2)}，${average} ${activeIntraday.reference.toFixed(2)}，量 ${activeIntraday.volume}`
    : activeBar
      ? `${activeBar.date}，开 ${activeBar.open}，高 ${activeBar.high}，低 ${activeBar.low}，收 ${activeBar.close}，涨跌幅 ${activeBar.pct_change}%`
      : undefined;

  function selectPoint(index: number) {
    const i = Math.max(0, Math.min(size - 1, index));
    const stamp = period === "intraday" ? allIntraday[i]?.time : visibleBars[i]?.date;
    if (stamp) setCursor(old => old?.key === cursorKey && old.stamp === stamp ? old : { key: cursorKey, stamp });
  }

  const selectedPoint = hoverIdx !== null;
  useEffect(() => {
    if (!selectedPoint) return;
    const clear = (event: PointerEvent) => {
      if (!wrapperRef.current?.contains(event.target as Node)) setCursor(null);
    };
    document.addEventListener("pointerdown", clear, true);
    return () => document.removeEventListener("pointerdown", clear, true);
  }, [selectedPoint]);

  const drawChart = useCallback(() => {
    const canvas = canvasRef.current;
    const wrapper = wrapperRef.current;
    if (!canvas || !wrapper) return;

    const width = wrapper.clientWidth;
    if (width <= 0) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const pixelWidth = Math.floor(width * dpr);
    const pixelHeight = Math.floor(height * dpr);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth;
      canvas.height = pixelHeight;
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
    }

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const { padL, plotW } = plotBounds(width);
    const padT = 10;
    const padB = 20;
    const totalPlotH = Math.max(80, height - padT - padB);
    const priceH = Math.floor(totalPlotH * 0.72);
    const volTop = padT + priceH + 8;
    const volH = Math.max(24, totalPlotH - priceH - 8);

    const isMissing = !payload || payload.status === "MISSING";
    if (isMissing) {
      ctx.fillStyle = "#64748B";
      ctx.font = "12px Inter, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(loading ? "加载行情中…" : "暂无可核验的行情", width / 2, height / 2);
      return;
    }

    // Subtle horizontal grid lines
    ctx.strokeStyle = "#F1F5F9";
    ctx.lineWidth = 1;
    for (let g = 0; g <= 3; g++) {
      const y = padT + (priceH * g) / 3;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + plotW, y);
      ctx.stroke();
    }

    const effectiveLu = limitUpPrice ?? payload.limit_up_price;

    if (period === "intraday") {
      if (allIntraday.length === 0) {
        ctx.fillStyle = "#64748B";
        ctx.font = "12px Inter, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("暂无分时数据", width / 2, height / 2);
        return;
      }

      const prevClose = payload.prev_close ?? allIntraday[0].price;
      const vals = allIntraday.flatMap((pt) => [pt.price, pt.reference]);
      if (prevClose) vals.push(prevClose);
      let minP = Math.min(...vals);
      let maxP = Math.max(...vals);
      const span = Math.max(maxP - minP, prevClose * 0.008, 0.02);
      minP -= span * 0.1;
      maxP += span * 0.1;
      const rangeP = maxP - minP;

      const yOf = (p: number) => padT + ((maxP - p) / rangeP) * priceH;
      const n = allIntraday.length;
      const xOf = (i: number) => padL + (n <= 1 ? plotW / 2 : (i / (n - 1)) * plotW);

      // Prev close dashed reference line
      if (prevClose >= minP && prevClose <= maxP) {
        const yPrev = yOf(prevClose);
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "#94A3B8";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, yPrev);
        ctx.lineTo(padL + plotW, yPrev);
        ctx.stroke();
        ctx.restore();
      }

      // Limit-up reference line when within visible range
      if (effectiveLu && effectiveLu >= minP && effectiveLu <= maxP) {
        const yLu = yOf(effectiveLu);
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = "rgba(220, 38, 38, 0.65)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, yLu);
        ctx.lineTo(padL + plotW, yLu);
        ctx.stroke();
        ctx.restore();
      }

      // Area fill under intraday line
      const lastPrice = allIntraday[n - 1].price;
      const isUp = lastPrice >= prevClose;
      const lineStroke = isUp ? "#DC2626" : "#059669";
      const grad = ctx.createLinearGradient(0, padT, 0, padT + priceH);
      grad.addColorStop(0, isUp ? "rgba(220,38,38,0.18)" : "rgba(5,150,105,0.18)");
      grad.addColorStop(1, isUp ? "rgba(220,38,38,0.01)" : "rgba(5,150,105,0.01)");

      ctx.beginPath();
      allIntraday.forEach((pt, i) => {
        const x = xOf(i);
        const y = yOf(pt.price);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.lineTo(xOf(n - 1), padT + priceH);
      ctx.lineTo(xOf(0), padT + priceH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // Price curve
      ctx.beginPath();
      allIntraday.forEach((pt, i) => {
        const x = xOf(i);
        const y = yOf(pt.price);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = lineStroke;
      ctx.lineWidth = 1.75;
      ctx.stroke();

      if (n === 1) {
        ctx.beginPath();
        ctx.arc(xOf(0), yOf(lastPrice), 3.5, 0, 2 * Math.PI);
        ctx.fillStyle = lineStroke;
        ctx.fill();
      }

      // Arithmetic mean for indices, provider average for individual stocks.
      ctx.beginPath();
      allIntraday.forEach((pt, i) => {
        const x = xOf(i);
        const y = yOf(pt.reference);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = "#D97706";
      ctx.lineWidth = 1.25;
      ctx.stroke();

      // Volume bars
      const maxVol = Math.max(1, ...allIntraday.map((pt) => pt.volume));
      const barW = Math.max(1, Math.min(14, (plotW / n) * 0.65));
      allIntraday.forEach((pt, i) => {
        const prevP = i > 0 ? allIntraday[i - 1].price : prevClose;
        const x = xOf(i) - barW / 2;
        const h = (pt.volume / maxVol) * volH;
        ctx.fillStyle = pt.price >= prevP ? "rgba(220,38,38,0.55)" : "rgba(5,150,105,0.55)";
        ctx.fillRect(x, volTop + volH - h, barW, h);
      });

      // Right price axis labels
      ctx.fillStyle = "#64748B";
      ctx.font = "10px ui-monospace, monospace";
      ctx.textAlign = "left";
      for (let g = 0; g <= 3; g++) {
        const pVal = maxP - (rangeP * g) / 3;
        const y = padT + (priceH * g) / 3;
        ctx.fillText(pVal.toFixed(2), padL + plotW + 6, y + 3);
      }

      // Bottom time labels
      ctx.fillStyle = "#64748B";
      ctx.textAlign = "center";
      const labelIndices = n === 1 ? [0] : n === 2 ? [0, 1] : [0, Math.floor(n / 2), n - 1];
      labelIndices.forEach((idx, pos) => {
        if (allIntraday[idx]) {
          const x = xOf(idx);
          ctx.textAlign = n === 1 ? "center" : pos === 0 ? "left" : idx === n - 1 ? "right" : "center";
          ctx.fillText(allIntraday[idx].time, x, height - 4);
        }
      });

      // Crosshair
      if (hoverIdx !== null && allIntraday[hoverIdx]) {
        const hx = xOf(hoverIdx);
        const hy = yOf(allIntraday[hoverIdx].price);
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = "#475569";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hx, padT);
        ctx.lineTo(hx, volTop + volH);
        ctx.moveTo(padL, hy);
        ctx.lineTo(padL + plotW, hy);
        ctx.stroke();
        ctx.restore();

        ctx.beginPath();
        ctx.arc(hx, hy, 3.5, 0, Math.PI * 2);
        ctx.fillStyle = lineStroke;
        ctx.fill();
        ctx.strokeStyle = "#FFFFFF";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }
      return;
    }

    // DAILY K-LINE CANDLESTICKS
    if (visibleBars.length === 0) {
      ctx.fillStyle = "#64748B";
      ctx.font = "12px Inter, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("暂无日K线数据", width / 2, height / 2);
      return;
    }

    const priceVals = visibleBars.flatMap((b) => {
      const arr = [b.high, b.low];
      if (b.ma5 !== null) arr.push(b.ma5);
      if (b.ma10 !== null) arr.push(b.ma10);
      if (b.ma20 !== null) arr.push(b.ma20);
      return arr;
    });
    let minP = Math.min(...priceVals);
    let maxP = Math.max(...priceVals);
    const span = Math.max(maxP - minP, minP * 0.02, 0.05);
    minP -= span * 0.08;
    maxP += span * 0.08;
    const rangeP = maxP - minP;

    const yOf = (p: number) => padT + ((maxP - p) / rangeP) * priceH;
    const n = visibleBars.length;
    const step = plotW / n;
    const candleW = Math.max(1.2, Math.min(14, step * 0.66));
    const xCenter = (i: number) => padL + i * step + step / 2;

    // Optional limit-up reference line
    if (effectiveLu && effectiveLu >= minP && effectiveLu <= maxP) {
      const yLu = yOf(effectiveLu);
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = "rgba(220, 38, 38, 0.7)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, yLu);
      ctx.lineTo(padL + plotW, yLu);
      ctx.stroke();
      ctx.restore();
    }

    // Candlesticks + Volume
    const maxVol = Math.max(1, ...visibleBars.map((b) => b.volume));
    visibleBars.forEach((b, i) => {
      const cx = xCenter(i);
      const isUp = b.close >= b.open;
      const color = isUp ? "#DC2626" : "#059669";

      // Wick
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(cx, yOf(b.high));
      ctx.lineTo(cx, yOf(b.low));
      ctx.stroke();

      // Body
      const yOpen = yOf(b.open);
      const yClose = yOf(b.close);
      const bodyTop = Math.min(yOpen, yClose);
      const bodyH = Math.max(1.5, Math.abs(yClose - yOpen));
      ctx.fillStyle = color;
      ctx.fillRect(cx - candleW / 2, bodyTop, candleW, bodyH);

      // Volume bar
      const vh = (b.volume / maxVol) * volH;
      ctx.fillStyle = isUp ? "rgba(220,38,38,0.55)" : "rgba(5,150,105,0.55)";
      ctx.fillRect(cx - candleW / 2, volTop + volH - vh, candleW, vh);
    });

    // Moving Averages (MA5, MA10, MA20)
    const drawMa = (key: "ma5" | "ma10" | "ma20", stroke: string) => {
      ctx.beginPath();
      let started = false;
      visibleBars.forEach((b, i) => {
        const val = b[key];
        if (val === null) return;
        const x = xCenter(i);
        const y = yOf(val);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      if (started) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
    };
    drawMa("ma5", "#D97706");
    drawMa("ma10", "#2563EB");
    drawMa("ma20", "#475569");

    // Right price axis
    ctx.fillStyle = "#64748B";
    ctx.font = "10px ui-monospace, monospace";
    ctx.textAlign = "left";
    for (let g = 0; g <= 3; g++) {
      const pVal = maxP - (rangeP * g) / 3;
      const y = padT + (priceH * g) / 3;
      ctx.fillText(pVal.toFixed(2), padL + plotW + 6, y + 3);
    }

    // Bottom dates
    ctx.fillStyle = "#64748B";
    const dayLabels = n === 1 ? [0] : n === 2 ? [0, 1] : [0, Math.floor(n / 2), n - 1];
    dayLabels.forEach((idx, pos) => {
      if (visibleBars[idx]) {
        ctx.textAlign = n === 1 ? "center" : pos === 0 ? "left" : idx === n - 1 ? "right" : "center";
        ctx.fillText(visibleBars[idx].date.slice(5), xCenter(idx), height - 4);
      }
    });

    // Crosshair
    if (hoverIdx !== null && visibleBars[hoverIdx]) {
      const b = visibleBars[hoverIdx];
      const hx = xCenter(hoverIdx);
      const hy = yOf(b.close);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "#475569";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, volTop + volH);
      ctx.moveTo(padL, hy);
      ctx.lineTo(padL + plotW, hy);
      ctx.stroke();
      ctx.restore();
    }
  }, [payload, period, allIntraday, visibleBars, hoverIdx, height, limitUpPrice, loading]);

  // Redraw via requestAnimationFrame whenever local state or container width changes
  useEffect(() => {
    const raf = requestAnimationFrame(drawChart);
    return () => cancelAnimationFrame(raf);
  }, [drawChart]);

  const drawOnResize = useEffectEvent(drawChart);
  useEffect(() => {
    const el = wrapperRef.current;
    if (!el) return;
    let frame = 0;
    const obs = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => drawOnResize());
    });
    obs.observe(el);
    return () => {
      cancelAnimationFrame(frame);
      obs.disconnect();
    };
  }, []);

  function pick(clientX: number) {
    const canvas = canvasRef.current;
    if (!canvas || !size) return;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width) return;
    const { padL, plotW } = plotBounds(canvas.clientWidth);
    const chartX = (clientX - rect.left) * canvas.clientWidth / rect.width - padL;
    const ratio = Math.min(1, Math.max(0, chartX / plotW));
    selectPoint(period === "intraday" ? Math.round(ratio * (size - 1)) : Math.floor(ratio * size));
  }

  const maxOffset = Math.max(0, allBars.length - visibleBars.length);
  const offset = Math.min(maxOffset, panOffset);
  function moveTo(next: number) {
    setPanOffset(Math.min(maxOffset, Math.max(0, next)));
    setCursor(null);
  }
  function zoom(delta: number) {
    const next = Math.max(16, Math.min(allBars.length, Math.min(visibleCount, allBars.length) + delta));
    setVisibleCount(next);
    setPanOffset(Math.min(offset, Math.max(0, allBars.length - next)));
    setCursor(null);
  }
  // Only an explicitly focused K-line consumes the wheel. Page and browser zoom keep their defaults.
  const wheelZoom = useEffectEvent((event: WheelEvent) => {
    if (period !== "day" || !size || document.activeElement !== wrapperRef.current ||
        event.ctrlKey || event.metaKey || Math.abs(event.deltaY) < 4) return;
    if (event.deltaY > 0 ? size >= allBars.length : size <= 16) return;
    event.preventDefault();
    zoom(event.deltaY > 0 ? 6 : -6);
  });
  useEffect(() => {
    const el = wrapperRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => wheelZoom(e);
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  function switchPeriod(next: "day" | "intraday") {
    setEarlyKey("");
    if (next === period) return;
    setPeriod(next);
    moveTo(0);
  }
  function onKey(e: React.KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey || !size) return;
    switch (e.key) {
      case "Home": selectPoint(0); break;
      case "End": selectPoint(size - 1); break;
      case "ArrowLeft": case "ArrowDown": selectPoint(at - 1); break;
      case "ArrowRight": case "ArrowUp": selectPoint(at + 1); break;
      case "PageDown": selectPoint(at - 10); break;
      case "PageUp": selectPoint(at + 10); break;
      case "Escape": setCursor(null); break;
      default: return;
    }
    e.preventDefault();
  }
  function endDrag(e: React.PointerEvent<HTMLDivElement>) {
    if (dragRef.current.pointer === e.pointerId) dragRef.current.pointer = -1;
  }

  return (
    <div className="space-y-2">
      {/* Top Toolbar & Local Readout Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          {title && <span className="text-xs font-bold text-slate-900">{title}</span>}
          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200/80 text-[11px]">
            <button
              type="button"
              aria-pressed={period === "intraday" && !early}
              disabled={early && !minutes.trading.length}
              onClick={() => switchPeriod("intraday")}
              className={`min-h-8 min-w-11 px-2.5 py-1 rounded-md font-semibold cursor-pointer transition-colors ${
                period === "intraday" && !early
                  ? "bg-white text-slate-900 shadow-2xs"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              分时
            </button>
            <button
              type="button"
              aria-pressed={period === "day"}
              onClick={() => switchPeriod("day")}
              className={`min-h-8 min-w-11 px-2.5 py-1 rounded-md font-semibold cursor-pointer transition-colors ${
                period === "day"
                  ? "bg-white text-slate-900 shadow-2xs"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              日K
            </button>
            {period === "intraday" && minutes.early.length > 0 && (
              <button type="button" aria-pressed={early}
                className={`min-h-8 min-w-11 px-2.5 py-1 rounded-md font-semibold cursor-pointer ${
                  early ? "bg-white text-slate-900 shadow-2xs" : "text-slate-500 hover:text-slate-800"
                }`}
                onClick={() => { setCursor(null); setEarlyKey(dayKey); }}>
                盘前
              </button>
            )}
          </div>
          {payload?.source && (
            <span className="text-xs text-slate-600">
              {SOURCE_TEXT[payload.source] || payload.source}{payload.trade_date && " · " + payload.trade_date}
              {delayed && <span className="ml-2 text-amber-800">图表尚未更新</span>}
            </span>
          )}
        </div>

        {period === "day" && allBars.length > 0 && (
          <div role="group" aria-label="日K图范围" className="candle-tools flex gap-1">
            <button type="button" title="较早交易日" aria-label="较早交易日" disabled={offset >= maxOffset}
              onClick={() => moveTo(offset + Math.floor(size / 2))}><ChevronLeft size={16} /></button>
            <button type="button" title="较晚交易日" aria-label="较晚交易日" disabled={!offset}
              onClick={() => moveTo(offset - Math.floor(size / 2))}><ChevronRight size={16} /></button>
            <button type="button" title="放大K线" aria-label="放大K线" disabled={size <= 16}
              onClick={() => zoom(-10)}><ZoomIn size={16} /></button>
            <button type="button" title="缩小K线" aria-label="缩小K线" disabled={size >= allBars.length}
              onClick={() => zoom(10)}><ZoomOut size={16} /></button>
            <button type="button" title="回到最新" aria-label="回到最新" disabled={!offset}
              onClick={() => moveTo(0)}><RotateCcw size={16} /></button>
          </div>
        )}
      </div>

      {/* Live OHLCV / MA / VWAP Readout Strip */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs font-num bg-slate-50/90 border border-slate-100 rounded-lg px-2.5 py-1.5 min-h-[28px]">
        {loading ? (
          <span className="text-slate-600">正在获取行情…</span>
        ) : period === "intraday" && activeIntraday ? (
          <>
            <span className="text-slate-500">{activeIntraday.time}</span>
            <span className="font-bold text-slate-900">价 {activeIntraday.price.toFixed(2)}</span>
            <span className="text-amber-800 font-semibold">{average} {activeIntraday.reference.toFixed(2)}</span>
            <span className="text-slate-500">量 {Math.round(activeIntraday.volume).toLocaleString()}</span>
          </>
        ) : period === "day" && activeBar ? (
          <>
            <span className="text-slate-500">{activeBar.date}</span>
            <span>开 {activeBar.open.toFixed(2)}</span>
            <span>高 {activeBar.high.toFixed(2)}</span>
            <span>低 {activeBar.low.toFixed(2)}</span>
            <span className={activeBar.pct_change >= 0 ? "text-red-600 font-bold" : "text-emerald-600 font-bold"}>
              收 {activeBar.close.toFixed(2)} ({activeBar.pct_change >= 0 ? "+" : ""}
              {activeBar.pct_change.toFixed(2)}%)
            </span>
            {activeBar.ma5 !== null && <span className="text-amber-600">MA5 {activeBar.ma5.toFixed(2)}</span>}
            {activeBar.ma10 !== null && <span className="text-blue-600">MA10 {activeBar.ma10.toFixed(2)}</span>}
            {activeBar.ma20 !== null && <span className="text-slate-600">MA20 {activeBar.ma20.toFixed(2)}</span>}
          </>
        ) : (
          <span className="text-slate-600">暂无可核验的行情</span>
        )}
        {needsRequest && !loading && (delayed || !size) && (
          <button type="button" className="text-blue-700 underline cursor-pointer" onClick={() => setRetry(n => n + 1)}>重新获取</button>
        )}
      </div>

      {/* Pure Local Canvas Surface */}
      <div
        ref={wrapperRef}
        className="relative w-full select-none touch-pan-y touch-pinch-zoom cursor-crosshair rounded-xl ring-1 ring-slate-100 bg-white overflow-hidden focus-visible:outline-2 focus-visible:outline-blue-600"
        style={{ height }}
        role={size ? "slider" : undefined}
        tabIndex={size ? 0 : undefined}
        aria-label={size ? `${title ?? code}${early ? "盘前" : period === "intraday" ? "分时" : "日K"}，方向键逐点查看` : undefined}
        aria-valuemin={size ? 0 : undefined}
        aria-valuemax={size ? size - 1 : undefined}
        aria-valuenow={size ? at : undefined}
        aria-valuetext={valueText}
        onKeyDown={onKey}
        onBlur={() => setCursor(null)}
        onPointerDown={e => {
          if (!e.isPrimary || e.button !== 0 || !size) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          if (period === "day" && e.pointerType === "mouse") {
            dragRef.current = { pointer: e.pointerId, startX: e.clientX, startOffset: offset };
          }
          pick(e.clientX);
        }}
        onPointerMove={e => {
          if (!e.isPrimary) return;
          if (dragRef.current.pointer === e.pointerId && period === "day" && size) {
            const step = plotBounds(e.currentTarget.clientWidth).plotW / size;
            const delta = Math.round((e.clientX - dragRef.current.startX) / step);
            moveTo(dragRef.current.startOffset + delta);
          } else if (e.pointerType === "mouse" || e.buttons) pick(e.clientX);
        }}
        onPointerUp={endDrag}
        onLostPointerCapture={endDrag}
        onPointerCancel={e => { endDrag(e); setCursor(null); }}
        onPointerLeave={e => { if (e.pointerType === "mouse") setCursor(null); }}
      >
        <canvas ref={canvasRef} aria-hidden="true" className="block w-full h-full" />
      </div>
      {average === "时均" && period === "intraday" && (
        <p className="footnote">{early
          ? "盘前参考点位单独计算，不计入交易时段。"
          : "时均线取交易时段已报点位的算术平均。"} 成交量按行情源口径。</p>
      )}
    </div>
  );
}
