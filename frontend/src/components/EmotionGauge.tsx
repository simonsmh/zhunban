"use client";

import React from "react";
import { isMissing } from "@/lib/format";

interface EmotionGaugeProps {
  temp: number | null;
  cycleCode: string;
  cycleLabel: string;
  missingInputs: string[];
}

export function EmotionGauge({ temp, cycleCode, cycleLabel, missingInputs }: EmotionGaugeProps) {
  const missing = isMissing(temp);
  const clamped = missing ? 0 : Math.min(100, Math.max(0, temp));

  // Precision SVG semicircle geometry (cx=120, cy=114, r=86)
  const cx = 120;
  const cy = 114;
  const r = 86;

  const polarToCartesian = (degFromLeft: number) => {
    const rad = ((180 - degFromLeft) * Math.PI) / 180;
    return {
      x: cx + r * Math.cos(rad),
      y: cy - r * Math.sin(rad),
    };
  };

  const arcSegment = (startPct: number, endPct: number) => {
    const startDeg = (startPct / 100) * 180;
    const endDeg = (endPct / 100) * 180;
    const p1 = polarToCartesian(startDeg);
    const p2 = polarToCartesian(endDeg);
    return `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)} A ${r} ${r} 0 0 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`;
  };

  const valueDeg = (clamped / 100) * 180;
  const pointer = polarToCartesian(valueDeg);

  const activeColor =
    missing || cycleCode === "UNKNOWN"
      ? "#94A3B8"
      : cycleCode === "EBB"
        ? "#334155"
        : clamped <= 25
          ? "#2563EB"
          : clamped <= 75
            ? "#D97706"
            : "#DC2626";

  const badgeStyle =
    cycleCode === "LAUNCH"
      ? "bg-amber-50 text-amber-800 border-amber-200/80"
      : cycleCode === "CLIMAX"
        ? "bg-red-50 text-red-700 border-red-200/80"
        : cycleCode === "EBB"
          ? "bg-slate-900 text-white border-slate-900"
          : cycleCode === "ICE"
            ? "bg-blue-50 text-blue-700 border-blue-200/80"
            : "bg-slate-100 text-slate-500 border-slate-200";

  return (
    <div className="relative flex flex-col items-center justify-center w-full py-1">
      <svg aria-hidden="true" viewBox="0 0 240 132" className="w-full max-w-[260px] overflow-visible">
        {/* Background zone tracks: Ice (0-25), Launch (25-75), Climax (75-100) */}
        <path
          d={arcSegment(0, 24)}
          fill="none"
          stroke="hsl(217 91% 92%)"
          strokeWidth="12"
          strokeLinecap="round"
        />
        <path
          d={arcSegment(26, 74)}
          fill="none"
          stroke="hsl(43 96% 89%)"
          strokeWidth="12"
          strokeLinecap="round"
        />
        <path
          d={arcSegment(76, 100)}
          fill="none"
          stroke="hsl(0 86% 92%)"
          strokeWidth="12"
          strokeLinecap="round"
        />

        {/* Active progress arc */}
        {!missing && clamped > 0 && (
          <path
            d={arcSegment(0, clamped)}
            fill="none"
            stroke={activeColor}
            strokeWidth="12"
            strokeLinecap="round"
            style={{ transition: "all 400ms cubic-bezier(0.22, 1, 0.36, 1)" }}
          />
        )}

        {/* Threshold scale labels */}
        <text x="16" y="124" className="fill-slate-400 text-[9px] font-num">
          0°
        </text>
        <text x="58" y="42" className="fill-slate-400 text-[9px] font-num">
          25°
        </text>
        <text x="166" y="42" className="fill-slate-400 text-[9px] font-num">
          75°
        </text>
        <text x="210" y="124" className="fill-slate-400 text-[9px] font-num">
          100°
        </text>

        {/* Precision dial indicator marker */}
        {!missing && (
          <g style={{ transition: "transform 400ms cubic-bezier(0.22, 1, 0.36, 1)" }}>
            <circle cx={pointer.x} cy={pointer.y} r="7" fill="#FFFFFF" stroke={activeColor} strokeWidth="3.5" />
          </g>
        )}
      </svg>

      <div className="-mt-12 flex flex-col items-center text-center">
        <div
          className={`font-num font-bold tracking-tight ${
            missing ? "text-slate-600 text-sm py-2" : "text-3xl text-slate-900"
          }`}
        >
          {missing ? "情绪温度暂缺" : `${clamped.toFixed(1)}°`}
        </div>
        <span
          className={`mt-1 px-2.5 py-0.5 rounded-full text-[11px] font-semibold border ${badgeStyle}`}
        >
          {cycleLabel}
        </span>
      </div>
      {missing && missingInputs.length > 0 && (
        <p className="footnote mt-2 px-1 text-center">
          尚缺{missingInputs.join("、")}
        </p>
      )}
    </div>
  );
}
