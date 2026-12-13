"use client";

import { SearchControl } from "@/components/WorkspaceFinder";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import Link from "@/components/WorkspaceLink";
import { useView } from "@/lib/resource";
import { useId, useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { ChevronRight, RefreshCw } from "lucide-react";
import { amount, direction, number, percent, type Etfs, type Fund, type FundChart, type FundSample, type Group, type Point } from "@/lib/investing";

export function Heading({ title, subtitle, children }: { title: string; subtitle?: ReactNode; children?: ReactNode }) {
  return <div className="page-heading">
    <div className="heading-name"><h1>{title}</h1>{subtitle && <span>{subtitle}</span>}<SearchControl compact/></div>{children}
  </div>;
}

export function Refresh({ run, busy = false }: { run: () => Promise<unknown>; busy?: boolean }) {
  const [loading, setLoading] = useState(false);
  return <button className="button refresh" disabled={loading || busy} type="button" aria-label="刷新" title="刷新"
    onClick={async () => { setLoading(true); try { await run(); } finally { setLoading(false); } }}>
    <RefreshCw className={loading || busy ? "animate-spin" : ""} /><span>刷新</span>
  </button>;
}

export function Segments<T extends string>({ label, items, value, set }: {
  label: string; items: readonly (readonly [T, string])[]; value: T; set: (value: T) => void;
}) {
  return <ToggleGroup aria-label={label} className="segments" spacing={0} value={[value]}
    onValueChange={next => {
      const selected = items.find(([id]) => id === next[0]);
      if (selected) set(selected[0]);
    }}>
    {items.map(([id, title]) => <ToggleGroupItem key={id} value={id}>{title}</ToggleGroupItem>)}
  </ToggleGroup>;
}

export function Message({ text, action }: { text: string; action?: () => void }) {
  return <div className="empty" role="status">{text}{action &&
    <button type="button" className="text-btn" onClick={action}>重新获取</button>}</div>;
}

function chartGeometry(points: Point[], comparison?: Point[]) {
  let min = Infinity, max = -Infinity;
  for (const values of [points, comparison]) {
    if (!values) continue;
    for (let i = 0; i < values.length; i++) {
      min = Math.min(min, values[i][1]);
      max = Math.max(max, values[i][1]);
    }
  }
  const pad = (max - min) * 0.1 || Math.max(Math.abs(max) * 0.01, 0.001);
  const lower = min >= 0 ? Math.max(0, min - pad) : min - pad;
  const upper = max === 0 && min < 0 ? 0 : max + pad;
  const y = (n: number) => 200 * (upper - n) / (upper - lower);
  const x = (index: number) => 700 * index / Math.max(1, points.length - 1);
  // Both series use the same trading dates. Keep each point, but format
  // horizontal coordinates only once for this pair of SVG paths.
  const coords = points.map((_, i) => (i ? "L" : "M") + Math.round(x(i) * 100) / 100 + ",");
  const path = (p: Point[]) => p.map((row, i) => coords[i] + Math.round(y(row[1]) * 100) / 100).join("");
  const ticks = [upper, (upper + lower) / 2, lower];
  return { line: path(points), compare: comparison && path(comparison), x, y, ticks };
}

/** A chart built from the actual daily observations, with one shared axis and accessible cursor. */
export function SeriesChart({ points, comparison, label, digits = 3, unit = "", axis = false, compareLabel, band, precision = digits }: {
  points: Point[]; comparison?: Point[]; label: string; digits?: number; unit?: string; axis?: boolean; compareLabel?: string;
  band?: { start: number; end: number; bottom: number }; precision?: number;
}) {
  const fill = useId();
  const [at, setAt] = useState<number | null>(null);
  const { line, compare, x, y, ticks } = useMemo(() => chartGeometry(points, comparison), [points, comparison]);
  if (points.length < 2) return <Message text="没有足够的有效交易日" />;
  const index = at === null ? null : Math.min(points.length - 1, at);
  const cursor = index === null ? null : points[index];
  const intraday = points[0][0].length === 5 && points[0][0].includes(":");
  const acrossYears = !intraday && points.length >= 170 && points[0][0].slice(0, 4) !== points.at(-1)![0].slice(0, 4);
  const last = points.length - 1;
  const idx = index ?? last;
  // The line and the time scale use the same observed sessions, including skipped holidays.
  const divisions = last >= 16 ? 8 : last >= 8 ? 4 : last >= 4 ? 2 : 1;
  const key = (e: KeyboardEvent) => {
    if (e.key === "Escape") return setAt(null);
    const step = e.shiftKey ? 5 : 1;
    const changes: Record<string, number> = {
      Home: -last, End: last, ArrowRight: step, ArrowUp: step, ArrowLeft: -step, ArrowDown: -step,
      PageUp: 20, PageDown: -20,
    };
    if (!Object.hasOwn(changes, e.key) || e.altKey || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    setAt(Math.max(0, Math.min(last, idx + changes[e.key])));
  };
  const left = (x(idx) / 7) + "%";
  const ratio = intraday && comparison && comparison[idx][1] > 0 && points[idx][1] > 0
    ? number(points[idx][1] / comparison[idx][1]) + " 倍" : null;
  const compareText = comparison ? (compareLabel ? compareLabel + " " : intraday ? "前日 " : "基准 ") + number(comparison[idx][1], precision) + unit : "";
  const pointAt = (e: React.PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    setAt(Math.max(0, Math.min(points.length - 1, Math.round((points.length - 1) * (e.clientX - box.left) / box.width))));
  };
  return <div className={axis ? "series with-axis" : "series"} role="slider" tabIndex={0} aria-label={label}
    aria-valuemin={0} aria-valuemax={points.length - 1} aria-valuenow={idx}
    aria-valuetext={points[idx][0] + " · " + number(points[idx][1], precision) + unit + (compareText ? " · " + compareText : "") + (ratio ? " · " + ratio : "")}
    onKeyDown={key} onBlur={() => setAt(null)} onPointerCancel={() => setAt(null)}
    onPointerLeave={e => { if (e.pointerType !== "touch") setAt(null); }}
    onPointerDown={e => { e.currentTarget.focus({ preventScroll: true }); pointAt(e); }} onPointerMove={pointAt}>
    <div className="plot">
      {axis && <div className="y-axis">{ticks.map((n, i) => <span key={i}>{number(n, digits)}{unit}</span>)}</div>}
      <svg width="100%" height="100%" viewBox="0 0 700 200" preserveAspectRatio="none" aria-hidden>
        <defs><linearGradient id={fill} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor="#6297ff" stopOpacity=".36" />
          <stop offset="100%" stopColor="#6297ff" stopOpacity=".095" />
        </linearGradient></defs>
        {band && <rect x={x(band.start)} width={x(band.end)-x(band.start)} height="200" fill="#fff0d4" />}
        {[0, 50, 100, 150, 200].map(v => <path key={v} d={`M0 ${v}H700`} stroke="#cbd5e2"
          strokeDasharray={v === 200 ? "none" : "4 3"} vectorEffect="non-scaling-stroke" />)}
        <path d={line + "L700 200H0Z"} fill={`url(#${fill})`} />
        {compare && <path d={compare} fill="none" stroke="#65748c" strokeWidth="1.6" strokeDasharray="5 3" vectorEffect="non-scaling-stroke" />}
        <path d={line} fill="none" stroke="#1e42ed" strokeWidth="2" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
      </svg>
      {band && <i aria-hidden className="series-low" style={{
        left:x(band.bottom)/7+"%", top:y(points[band.bottom][1])/2+"%",
      }}/>}
      {cursor && <>
        <div className="chart-cursor" style={{ left }}>
          {comparison && <i className="comparison-dot" style={{ top: `${y(comparison[idx][1]) / 2}%` }} />}
          <i style={{ top: `${y(cursor[1]) / 2}%` }} />
        </div>
        <div className={`chart-tooltip${comparison ? " paired" : ""}`}
          style={{ left: idx > last / 2 ? `max(0px, ${left} - 10px - var(--tip))` : `min(100% - var(--tip), ${left} + 10px)` }}>
          <small>{cursor[0]}</small>
          <strong>{number(cursor[1], precision)}{unit}</strong>
          {comparison && <span>{compareText}</span>}
          {ratio && <span>量比 {ratio}</span>}
        </div>
      </>}
    </div>
    <div className={acrossYears ? "ticks long" : "ticks"} aria-hidden>{Array.from({ length: divisions + 1 }, (_, i) => {
      const session = Math.round(i * last / divisions);
      const eighth = i * 8 / divisions;
      const level = eighth % 2 ? 3 : eighth % 4 ? 2 : eighth % 8 ? 1 : 0;
      const stamp = points[session][0];
      return <span key={stamp} data-level={level} data-index={session} title={stamp} style={{ left: x(session) / 7 + "%" }}>
        {intraday ? stamp : acrossYears ? stamp.slice(0, 7) : stamp.slice(5)}
      </span>;
    })}</div>
  </div>;
}

function TurnoverChart({ tape }: { tape: NonNullable<FundChart["turnover"]> }) {
  const divisor = Math.max(tape.latest.at(-1)!, tape.prior.at(-1)!) >= 1e8 ? 1e8 : 1e4;
  const units = divisor === 1e8 ? "亿" : "万";
  const points = useMemo(() => tape.times.map((hm, i): Point => [hm, tape.latest[i] / divisor]), [tape, divisor]);
  const prior = useMemo(() => tape.times.map((hm, i): Point => [hm, tape.prior[i] / divisor]), [tape, divisor]);
  return <>
    <div className="legend"><span>{tape.day} 累计额</span><span>{tape.previous} 前日</span></div>
    <SeriesChart points={points} comparison={prior} label="最近两个收盘日的累计成交额，方向键查看同刻量比"
      axis digits={units === "万" ? 0 : 2} unit={units} />
    <p className="chart-caption">{tape.source} · 两日各 241 个时点，午休时段省略。全日总额已与日线核对。</p>
  </>;
}

function SampleAmounts({ samples }: { samples: FundSample[] }) {
  const scale = Math.max(...samples.flatMap(s => [s.amount, s.base || 0]));
  const previous = samples.find(s => s.base_timestamp)?.base_timestamp;
  function observation(stamp: string | null, value: number | null, source: string | null) {
    if (!stamp || !value) return <div className="sample-line muted">缺少同刻基线</div>;
    return <div className="sample-line" title={source || undefined}>
      <time dateTime={stamp}>{stamp.slice(11,19)}</time>
      <span><i style={{width: value / scale * 100 + "%"}} /></span>
      <b>{amount(value)}</b>
    </div>;
  }
  return <div className="sample-summary">
    <div className="legend">
      <span>{samples[0].timestamp.slice(0,10)} 抽样</span>
      {previous && <span>{previous.slice(0,10)} 前日</span>}
    </div>
    <ol className="sample-amounts" aria-label="盘中累计成交额对比，按时间倒序" tabIndex={0}>
      {samples.slice().reverse().map(s => <li key={s.slot}>
        <div>{observation(s.timestamp, s.amount, s.source)}
          {observation(s.base_timestamp, s.base, s.base_source)}</div>
        <strong>{s.base ? number(s.amount / s.base) + "×" : "—"}</strong>
      </li>)}
    </ol>
    <p className="chart-caption">仅显示已采到的 {samples.length} 个时点。每组上行为当日，下行为前一交易日，按实际时刻比较。缺少基线时不计算量比。</p>
  </div>;
}

const ranges = [["1", "1月"], ["3", "3月"], ["12", "1年"]] as const;
export function PricePanel({ chart, row, status, detail = false, loading, picker }: {
  chart?: FundChart; row?: Fund; status?: ReactNode; detail?: boolean; loading?: boolean; picker?: ReactNode;
}) {
  const [view, change] = useState<"daily"|"live"|"closed">("daily");
  const tape = detail && chart?.turnover;
  const samples = detail && row?.samples?.length ? row.samples : null;
  const live = view === "live" && samples;
  const amounts = view === "closed" && tape;
  const [range, set] = useView<string>(detail ? "detail-range" : "overview-range", "1");
  const points = useMemo(() => {
    if (!chart?.points.length) return [];
    const last = new Date(chart.points.at(-1)![0]);
    const day = last.getUTCDate();
    last.setUTCMonth(last.getUTCMonth() - Number(range), 1);
    const end = new Date(Date.UTC(last.getUTCFullYear(), last.getUTCMonth()+1, 0));
    last.setUTCDate(Math.min(day, end.getUTCDate()));
    const cutoff = last.toISOString().slice(0, 10);
    return chart.points.filter(([d]) => d >= cutoff);
  }, [range, chart]);
  const name = row?.name || chart?.name;
  const code = row?.thscode || chart?.thscode;
  return <section className="panel price-panel" aria-label="ETF 价格走势" aria-busy={loading || undefined}>
    {picker}
    <div className="price-title">
      <div>{detail || !code ? <h2>{name || "ETF 行情"}</h2> :
        <h2><Link prefetch={false} href={`/etf?code=${code}`} title="查看基金详情">{name || "ETF 行情"}<ChevronRight/></Link></h2>}
        <span>{code}</span></div>
      {!amounts && !live && <Segments label="走势区间" items={ranges} value={range} set={set} />}
      {(amounts || live) && <button className="text-btn" onClick={() => change("daily")}>返回日线</button>}
    </div>
    <div className="price-line">
      <b>{number(row?.price, 3)}</b><strong className={direction(row?.pct)}>{percent(row?.pct)}</strong>
      <span>成交额 <strong>{amount(row?.amount)}</strong></span>
    </div>
    {live ? <SampleAmounts samples={live} /> : amounts ? <TurnoverChart tape={amounts} /> : <>
      {loading && !points.length ? <Message text="读取收盘日线…" /> :
        <SeriesChart key={code + "-" + range} points={points} axis label={`${name || ""} 收盘价，使用方向键切换日期`} />}
      {status && <div className="chart-caption row-between wrap">{status}
        {samples && <button className="text-btn" onClick={() => change("live")}>盘中同刻对比<ChevronRight /></button>}
        {tape && <button className="text-btn" onClick={() => change("closed")}>{samples ? "最近两日分时" : "对比同刻成交额"}<ChevronRight /></button>}
      </div>}
    </>}
  </section>;
}

export function GroupTable({ board, limit, choose }: {
  board: Pick<Etfs, "groups">; limit?: number; choose?: (group: Group) => void;
}) {
  return <div className="table-scroll">
    <table className="clean-table group-table">
      <thead><tr><th>分组</th><th title="当日有效 / 目录总数">基金数</th><th>成交额</th>
        <th title="按当下成交额加权的 ETF 涨跌幅">ETF 涨跌</th><th title="可比集合成交额之和的比值">同期量比</th></tr></thead>
      <tbody>{board.groups.slice(0, limit).map(g => <tr key={g.name}>
        <td>{choose ? <button className="table-link" onClick={() => choose(g)}>{g.name}<ChevronRight /></button> :
          <Link className="table-link" prefetch={false} href={`/etf?group=${encodeURIComponent(g.name)}`}>{g.name}<ChevronRight /></Link>}</td>
        <td>{g.covered === g.count ? g.count : `${g.covered}/${g.count}`}</td>
        <td>{amount(g.amount)}</td><td className={direction(g.pct)}>{percent(g.pct)}</td>
        <td title={`${g.paired} 只可比，基线 ${amount(g.base)}`}>{g.ratio == null ? "—" : number(g.ratio) + "×"}</td>
      </tr>)}</tbody>
    </table>
  </div>;
}
