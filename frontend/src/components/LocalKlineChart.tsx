"use client";

import React, { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import { RotateCcw, ZoomIn, ZoomOut } from "lucide-react";
import { api } from "@/lib/api";
import type { IntradayBar, KlineBar, KlineResponse } from "@/lib/types";

interface LocalKlineChartProps {
  code: string;
  title?: string;
  isIndex?: boolean;
  scenarioKey?: string;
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

export function LocalKlineChart({
  code,
  title,
  isIndex = false,
  scenarioKey = "",
  defaultPeriod = "intraday",
  height = 240,
  limitUpPrice = null,
  intradaySnapshot,
  waitForIntradaySnapshot = false,
}: LocalKlineChartProps) {
  const [period, setPeriod] = useState<"intraday" | "day">(defaultPeriod);
  const [result, setResult] = useState<{ key: string; data: KlineResponse | null } | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [visibleCount, setVisibleCount] = useState<number>(48);
  const [panOffset, setPanOffset] = useState<number>(0);
  const requestKey = `${scenarioKey}:${code}:${period}:${isIndex}`;
  const snapshot = period === "intraday" ? intradaySnapshot : undefined;
  const needsRequest = !snapshot && !(period === "intraday" && waitForIntradaySnapshot);
  const payload = snapshot ?? (result?.key === requestKey ? result.data : null);
  const loading = !snapshot && result?.key !== requestKey;

  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragRef = useRef<{ active: boolean; startX: number; startOffset: number }>({
    active: false,
    startX: 0,
    startOffset: 0,
  });

  // Fetch data from backend data service and store locally for zero-dependency local redraw
  useEffect(() => {
    if (!needsRequest) return;
    let cancelled = false;
    void (async () => {
      try {
        const res = await api.getMarketKline(code, period, isIndex, 90, scenarioKey);
        if (!cancelled) {
          setResult({ key: requestKey, data: res });
          setHoverIdx(null);
          setPanOffset(0);
        }
      } catch {
        if (!cancelled) {
          setResult({ key: requestKey, data: null });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [code, period, isIndex, scenarioKey, needsRequest, requestKey]);

  const allBars: KlineBar[] = useMemo(() => payload?.bars ?? [], [payload]);
  const allIntraday: IntradayBar[] = useMemo(() => payload?.intraday ?? [], [payload]);

  const visibleBars = useMemo(() => {
    if (allBars.length === 0) return [];
    const count = Math.min(allBars.length, Math.max(16, visibleCount));
    const maxOffset = Math.max(0, allBars.length - count);
    const clampedOffset = Math.min(maxOffset, Math.max(0, panOffset));
    const end = allBars.length - clampedOffset;
    const start = Math.max(0, end - count);
    return allBars.slice(start, end);
  }, [allBars, visibleCount, panOffset]);

  const activeBar: KlineBar | null = useMemo(() => {
    if (period !== "day" || visibleBars.length === 0) return null;
    if (hoverIdx !== null && visibleBars[hoverIdx]) return visibleBars[hoverIdx];
    return visibleBars[visibleBars.length - 1];
  }, [period, visibleBars, hoverIdx]);

  const activeIntraday: IntradayBar | null = useMemo(() => {
    if (period !== "intraday" || allIntraday.length === 0) return null;
    if (hoverIdx !== null && allIntraday[hoverIdx]) return allIntraday[hoverIdx];
    return allIntraday[allIntraday.length - 1];
  }, [period, allIntraday, hoverIdx]);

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

    const padL = 8;
    const padR = width < 420 ? 48 : 58;
    const padT = 10;
    const padB = 20;
    const plotW = Math.max(40, width - padL - padR);
    const totalPlotH = Math.max(80, height - padT - padB);
    const priceH = Math.floor(totalPlotH * 0.72);
    const volTop = padT + priceH + 8;
    const volH = Math.max(24, totalPlotH - priceH - 8);

    const isMissing = !payload || payload.status === "MISSING";
    if (isMissing) {
      ctx.fillStyle = "#94A3B8";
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
        ctx.fillStyle = "#94A3B8";
        ctx.font = "12px Inter, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("暂无分时数据", width / 2, height / 2);
        return;
      }

      const prevClose = payload.prev_close ?? allIntraday[0].price;
      const vals = allIntraday.flatMap((pt) => [pt.price, pt.vwap]);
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

      // VWAP average curve (amber)
      ctx.beginPath();
      allIntraday.forEach((pt, i) => {
        const x = xOf(i);
        const y = yOf(pt.vwap);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = "#D97706";
      ctx.lineWidth = 1.25;
      ctx.stroke();

      // Volume bars
      const maxVol = Math.max(1, ...allIntraday.map((pt) => pt.volume));
      const barW = Math.max(1.5, (plotW / Math.max(1, n)) * 0.65);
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
      ctx.fillStyle = "#94A3B8";
      ctx.textAlign = "center";
      const labelIndices = [0, Math.floor(n / 2), n - 1];
      labelIndices.forEach((idx, pos) => {
        if (allIntraday[idx]) {
          const x = xOf(idx);
          ctx.textAlign = pos === 0 ? "left" : pos === 2 ? "right" : "center";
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
      ctx.fillStyle = "#94A3B8";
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
    const candleW = Math.max(3, Math.min(14, step * 0.66));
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
    ctx.fillStyle = "#94A3B8";
    [0, Math.floor(n / 2), n - 1].forEach((idx, pos) => {
      if (visibleBars[idx]) {
        ctx.textAlign = pos === 0 ? "left" : pos === 2 ? "right" : "center";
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

  const updateHoverByClientX = (clientX: number) => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const rect = wrapper.getBoundingClientRect();
    const padL = 8;
    const padR = rect.width < 420 ? 48 : 58;
    const plotW = Math.max(40, rect.width - padL - padR);
    const relX = Math.min(plotW, Math.max(0, clientX - rect.left - padL));
    const len = period === "intraday" ? allIntraday.length : visibleBars.length;
    if (len <= 0) return;
    const idx = Math.min(len - 1, Math.max(0, Math.floor((relX / plotW) * len)));
    setHoverIdx(idx);
  };

  const handleWheel = (e: React.WheelEvent) => {
    if (period !== "day" || allBars.length === 0) return;
    if (Math.abs(e.deltaY) < 4) return;
    e.preventDefault();
    setVisibleCount((prev) => {
      const next = e.deltaY > 0 ? prev + 6 : prev - 6;
      return Math.min(allBars.length, Math.max(16, next));
    });
  };

  return (
    <div className="space-y-2">
      {/* Top Toolbar & Local Readout Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          {title && <span className="text-xs font-bold text-slate-900">{title}</span>}
          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200/80 text-[11px]">
            <button
              type="button"
              onClick={() => setPeriod("intraday")}
              className={`px-2.5 py-0.5 rounded-md font-semibold cursor-pointer transition-colors ${
                period === "intraday"
                  ? "bg-white text-slate-900 shadow-2xs"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              分时
            </button>
            <button
              type="button"
              onClick={() => setPeriod("day")}
              className={`px-2.5 py-0.5 rounded-md font-semibold cursor-pointer transition-colors ${
                period === "day"
                  ? "bg-white text-slate-900 shadow-2xs"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              日K
            </button>
          </div>
          {payload?.source && (
            <span className="text-[10px] text-slate-400">
              {SOURCE_TEXT[payload.source] || payload.source}{payload.trade_date && " · " + payload.trade_date}
            </span>
          )}
        </div>

        {/* Zoom / Reset controls for Day K-line (PC + Mobile touch friendly) */}
        {period === "day" && allBars.length > 0 && (
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => setVisibleCount((c) => Math.max(16, c - 10))}
              className="p-1 rounded-md border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 cursor-pointer"
              title="放大K线"
            >
              <ZoomIn className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setVisibleCount((c) => Math.min(allBars.length, c + 10))}
              className="p-1 rounded-md border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 cursor-pointer"
              title="缩小K线"
            >
              <ZoomOut className="w-3.5 h-3.5" />
            </button>
            {panOffset > 0 && (
              <button
                type="button"
                onClick={() => setPanOffset(0)}
                className="p-1 rounded-md border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 cursor-pointer"
                title="回到最新"
              >
                <RotateCcw className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        )}
      </div>

      {/* Live OHLCV / MA / VWAP Readout Strip */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] font-num bg-slate-50/90 border border-slate-100 rounded-lg px-2.5 py-1.5 min-h-[28px]">
        {loading ? (
          <span className="text-slate-400">正在获取行情…</span>
        ) : period === "intraday" && activeIntraday ? (
          <>
            <span className="text-slate-500">{activeIntraday.time}</span>
            <span className="font-bold text-slate-900">价 {activeIntraday.price.toFixed(2)}</span>
            <span className="text-amber-600 font-semibold">均 {activeIntraday.vwap.toFixed(2)}</span>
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
          <span className="text-slate-400">—（暂无数据）</span>
        )}
      </div>

      {/* Pure Local Canvas Surface */}
      <div
        ref={wrapperRef}
        className="relative w-full select-none touch-pan-y cursor-crosshair rounded-xl border border-slate-100 bg-white overflow-hidden"
        style={{ height }}
        onWheel={handleWheel}
        onMouseDown={(e) => {
          if (period === "day") {
            dragRef.current = { active: true, startX: e.clientX, startOffset: panOffset };
          }
        }}
        onMouseMove={(e) => {
          if (dragRef.current.active && period === "day" && wrapperRef.current) {
            const dx = e.clientX - dragRef.current.startX;
            const stepPx = Math.max(4, wrapperRef.current.clientWidth / Math.max(16, visibleCount));
            const deltaBars = Math.round(dx / stepPx);
            const maxOffset = Math.max(0, allBars.length - Math.min(allBars.length, visibleCount));
            setPanOffset(Math.min(maxOffset, Math.max(0, dragRef.current.startOffset + deltaBars)));
          }
          updateHoverByClientX(e.clientX);
        }}
        onMouseUp={() => {
          dragRef.current.active = false;
        }}
        onMouseLeave={() => {
          dragRef.current.active = false;
          setHoverIdx(null);
        }}
        onTouchStart={(e) => {
          if (e.touches[0]) updateHoverByClientX(e.touches[0].clientX);
        }}
        onTouchMove={(e) => {
          if (e.touches[0]) updateHoverByClientX(e.touches[0].clientX);
        }}
        onTouchEnd={() => setHoverIdx(null)}
      >
        <canvas ref={canvasRef} className="block w-full h-full" />
      </div>
    </div>
  );
}
