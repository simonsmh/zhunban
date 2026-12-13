"use client";

import { isMissing } from "@/lib/format";
import type { MarketRisk } from "@/lib/types";

interface EmotionGaugeProps {
  temp: number | null;
  cycleCode: MarketRisk["cycle_code"];
  cycleLabel: string;
  missingInputs: string[];
}

export function EmotionGauge({ temp, cycleCode, cycleLabel, missingInputs }: EmotionGaugeProps) {
  const missing = isMissing(temp);
  const clamped = missing ? 0 : Math.min(100, Math.max(0, temp));
  const angle = (1 - clamped / 100) * Math.PI;
  const point = { x: 126 + 92 * Math.cos(angle), y: 114 - 92 * Math.sin(angle) };

  // The server may override temperature bands for a retreat, a pause or missing inputs.
  return (
    <div className="emotion-gauge" data-cycle={cycleCode}>
      <div className="emotion-scale">
        <svg aria-hidden viewBox="0 0 252 146" fill="none" strokeWidth="12" strokeLinecap="round">
          <path d="M34 114 A92 92 0 0 1 218 114" stroke="var(--line)" />
          {!missing && <>
            {clamped > 0 && <path d="M34 114 A92 92 0 0 1 218 114"
              stroke="currentColor" pathLength="100" strokeDasharray={clamped + ' 100'} />}
            <circle cx={point.x} cy={point.y} r="7" fill="white" stroke="currentColor" strokeWidth="4" />
          </>}
        </svg>
        <div className="emotion-ticks" aria-hidden>
          <span>0°</span><span>25°</span><span>75°</span><span>100°</span>
        </div>
        <div className="emotion-reading">
          <span>情绪温度</span>
          <b>{missing ? "暂缺" : clamped.toFixed(1) + "°"}</b>
          {cycleLabel !== "非交易时段" && <strong>{cycleLabel}</strong>}
        </div>
      </div>
      {missing && missingInputs.length > 0 && (
        <p className="footnote">尚缺{missingInputs.join("、")}</p>
      )}
    </div>
  );
}
