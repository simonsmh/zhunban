"use client";

import React from "react";
import { Cell, Pie, PieChart, ResponsiveContainer } from "recharts";
import { isMissing, MISSING_TEXT } from "@/lib/format";

interface EmotionGaugeProps {
  temp: number | null;
  cycleCode: string;
  cycleLabel: string;
}

export function EmotionGauge({ temp, cycleCode, cycleLabel }: EmotionGaugeProps) {
  const missing = isMissing(temp);
  const clamped = missing ? 0 : Math.min(100, Math.max(0, temp));

  const activeColor =
    missing || cycleCode === "UNKNOWN"
      ? "#94A3B8"
      : cycleCode === "EBB"
        ? "#475569"
        : clamped <= 25
          ? "#2563EB"
          : clamped <= 75
            ? "#D97706"
            : "#DC2626";

  const data = [
    { name: "value", value: clamped },
    { name: "rest", value: 100 - clamped },
  ];

  const badgeStyle =
    cycleCode === "LAUNCH"
      ? "bg-amber-50 text-amber-800 border-amber-200"
      : cycleCode === "CLIMAX"
        ? "bg-red-50 text-red-700 border-red-200"
        : cycleCode === "EBB"
          ? "bg-slate-800 text-white border-slate-800"
          : cycleCode === "ICE"
            ? "bg-blue-50 text-blue-700 border-blue-200"
            : "bg-slate-100 text-slate-500 border-slate-200";

  return (
    <div className="relative flex flex-col items-center justify-center w-full h-44">
      <ResponsiveContainer width="100%" height="100%">
        <PieChart>
          <Pie
            data={data}
            cx="50%"
            cy="78%"
            startAngle={180}
            endAngle={0}
            innerRadius={62}
            outerRadius={82}
            paddingAngle={0}
            dataKey="value"
            stroke="none"
            isAnimationActive={false}
          >
            <Cell fill={activeColor} />
            <Cell fill="#E5E7EB" />
          </Pie>
        </PieChart>
      </ResponsiveContainer>
      <div className="absolute bottom-3 flex flex-col items-center text-center">
        <div
          className={`font-num text-3xl font-bold tracking-tight ${
            missing ? "text-slate-400 text-base" : "text-slate-900"
          }`}
        >
          {missing ? MISSING_TEXT : `${clamped.toFixed(1)}°`}
        </div>
        <span className={`mt-1 px-2.5 py-0.5 rounded-full text-xs font-semibold border ${badgeStyle}`}>
          {cycleLabel}
        </span>
      </div>
    </div>
  );
}
