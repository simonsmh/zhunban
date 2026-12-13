"use client";

import { useState } from "react";
import { ZoomIn, ZoomOut } from "lucide-react";
import { SeriesChart } from "@/components/Investing";
import type { LossStats } from "@/components/MetricHelp";
import { Button } from "@/components/ui/button";
import { number, percent, type Point } from "@/lib/investing";
import { INVESTED, PROFIT, type Daily } from "@/lib/lab";

const elapsed = (from: string, to: string) => (Date.parse(to) - Date.parse(from)) / 86400000;

// Use the same units and cash flows as the account ledger. A deposit is
// neither profit nor recovery, even if it brings the balance to a new high.
function SincePeak({ peak, low }: { peak: Daily; low: Daily }) {
  const contribution = low[INVESTED] - peak[INVESTED];
  const change = low[PROFIT] - peak[PROFIT];
  return <>从前高到低点，{contribution > 0 && "扣除追加的 " + number(contribution, 0) + " 元后，"}
    账户{change < 0 ? "减少" : "增加"} {number(Math.abs(change))} 元。</>;
}

export default function DrawdownChart({ stats: s, points, comparison, label, ledger }: {
  stats: LossStats; points: Point[]; comparison?: Point[]; label: string; ledger?: Daily[];
}) {
  const [zoom, magnify] = useState(false);
  const peak = points.findIndex(([day]) => day === s.drawdown_peak);
  const low = points.findIndex(([day]) => day === s.drawdown_bottom);
  const end = points.findIndex(([day]) => day === (s.recovered ?? s.end));
  const valid = s.drawdown_pct < 0 && peak >= 0 && peak < low && low <= end;
  const canZoom = valid && (peak > 0 || end < points.length - 1);
  const cropped = zoom && canZoom;
  const offset = cropped ? peak : 0;
  const band = valid ? { start: peak - offset, end: end - offset, bottom: low - offset } : undefined;
  // The control series may already be below its own peak at our start date.
  // Clip the original drawdowns, never reset either high-water mark on zoom.
  const crop = (line: Point[]) => cropped ? line.slice(peak, end + 1) : line;
  const bottom = Math.abs(s.drawdown_pct) < .01 ? "跌幅不足 0.01%" : percent(s.drawdown_pct);
  const days = elapsed(s.drawdown_peak, s.recovered ?? s.end);
  return <>
    <SeriesChart key={String(cropped)} label={label + (cropped ? "，已放大最大回撤期" : "") + "，方向键查看每日明细"}
      points={crop(points)} comparison={comparison && crop(comparison)} axis unit="%" digits={1} precision={2}
      compareLabel={ledger ? "对照" : "基准"} band={band}/>
    {valid && <section className="loss-window" aria-label="最大回撤期">
      <div className="row-between wrap">
        <h3>最大回撤 <b>{bottom}</b></h3>
        {canZoom && <Button variant="ghost" aria-pressed={cropped} onClick={()=>magnify(!cropped)}>
          {cropped ? <><ZoomOut/>查看全程</> : <><ZoomIn/>放大这段</>}
        </Button>}
      </div>
      <dl>
        <div><dt>前高</dt><dd>{s.drawdown_peak}</dd></div>
        <div><dt>最低点</dt><dd>{s.drawdown_bottom}</dd></div>
        <div><dt>{s.recovered ? "收复前高" : "期末未收复"}</dt><dd>{s.recovered ?? s.end}</dd></div>
      </dl>
      <p>{s.recovered ? "回到前高共用 " + days + " 天。" : "距此前高已过 " + days + " 天。"}
        {ledger && <SincePeak peak={ledger[peak]} low={ledger[low]}/>}</p>
    </section>}
    {!s.drawdown_pct && <p className="chart-caption">这段时间，收盘净值没有从前高回落。</p>}
  </>;
}
