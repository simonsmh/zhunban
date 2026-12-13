"use client";

import { ArrowLeftRight, ArrowRight, ChevronDown, Download } from "lucide-react";
import { useEffect, useRef } from "react";
import Link from "@/components/WorkspaceLink";
import { csv, download, costLabels, freqLabels, planName } from "./LabControls";
import { locateSection } from "./LabSections";
import { number, percent, direction, type EtfDisclosure } from "@/lib/investing";
import { EQUITY, funds, mixWeights, symbols, type LabRun, type LabData } from "@/lib/lab";
import { useView } from "@/lib/resource";

// Subtract the two values the reader actually sees, down to the last cent
// or hundredth of a percentage point. Keep the ledgers at full precision.
const hundredths = (value: number) => Math.round(Number(number(value).replaceAll(",", "")) * 100);
const signed = (n: number) => (n > 0 ? "+" : "") + number(n / 100 || 0);

function profitText(left: number, right: number) {
  const diff = left - right;
  if (!diff) return "盈亏相同";
  const verb = left >= 0 && right >= 0 ? (diff > 0 ? "多赚" : "少赚")
    : left <= 0 && right <= 0 ? (diff > 0 ? "少亏" : "多亏")
    : (diff > 0 ? "净收益高" : "净收益低");
  return verb + " " + number(Math.abs(diff) / 100) + " 元";
}

const parts = (run: LabRun) => [...run.pnl, -run.stats.commission - run.stats.slippage];
const labels = [...funds, "交易成本"];

function saveDifference(run: LabRun, other: LabRun) {
  const { params: p, stats: s } = run;
  const params = (book: LabRun) => {
    const b = book.params;
    return planName(b) + (b.mix === "custom" ? " " + mixWeights(b).join("/") + "%" : "");
  };
  const left = [...parts(run), s.profit], right = [...parts(other), other.stats.profit];
  const exposure = (book: LabRun) => [book.stats.above_five, book.stats.participation_pct?.toFixed(6)];
  const rows = [...labels, "扣费盈亏"].map((label, i) => [
    label, symbols[i] || "", left[i].toFixed(6), right[i].toFixed(6), (left[i] - right[i]).toFixed(6),
    ((hundredths(left[i]) - hundredths(right[i])) / 100).toFixed(2), params(run), params(other),
    s.start, s.end, p.capital, p.monthlyContribution, s.invested, freqLabels[p.frequency], costLabels[p.funding],
    p.commissionBp, p.slippageBp, p.minimum, p.region ? "" : p.budgetPct, p.liquidityPct ?? "",
    ...exposure(run), ...exposure(other),
  ]);
  download("准板-盈亏差额-" + s.start + "至" + s.end + ".csv", csv([
    ["来源", "基金代码", "当前贡献（元）", "对照贡献（元）", "当前减对照（元）", "页面差额（元）", "当前方案", "对照方案",
      "建仓日", "末日", "初始本金", "每月追加", "各自累计投入", "调仓", "买入资金", "佣金bp", "滑点bp", "最低佣金", "目标波动（%）", "前日限额（%）",
      "当前超过当日成交额5%的笔数", "当前最高占比（%）", "对照超过当日成交额5%的笔数", "对照最高占比（%）"],
    ...rows,
  ]));
}

function showStarts() {
  const section = document.getElementById("lab-cohorts");
  if (!(section instanceof HTMLDetailsElement)) return;
  section.open = true;
  locateSection("lab-cohorts");
  section.querySelector("summary")?.focus({ preventScroll: true });
}

type Valuation = { data: LabData; basis?: EtfDisclosure["basis"]; run: LabRun; other: LabRun };

// Published NAV can lag the exchange close. Never apply it to today's units
// or an adjacent day, and never feed a later disclosure back into a replay.
function ValuationCheck({ data, basis, run, other }: Valuation) {
  const link = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    const top = history.state?.valuationReturn;
    if (!link.current || !Number.isFinite(top)) return;
    const frame = requestAnimationFrame(() => {
      const node = link.current;
      if (!node?.closest("details[open]")) return;
      node.focus({ preventScroll: true });
      const y = Math.min(Math.max(72, top), innerHeight - 112);
      window.scrollBy({ top: node.getBoundingClientRect().top - y, behavior: "instant" });
    });
    return () => cancelAnimationFrame(frame);
  }, []);
  if (!basis || basis.day < run.stats.start || basis.day > run.stats.end ||
    !Number.isFinite(basis.nav) || basis.nav <= 0 || !Number.isFinite(basis.close) || basis.close <= 0) return null;
  const fund = data.symbols.indexOf("513500.SH");
  if (fund < 0) return null;
  const close = data.closes.find(row => row[0] === basis.day)?.[fund + 1];
  if (close !== basis.close) return null;
  const idx = run.daily.findIndex(row => row[0] === basis.day);
  if (idx < 1 || other.daily[idx]?.[0] !== basis.day) return null;
  const dateRows = [run.daily[idx], other.daily[idx]];
  if (dateRows.every(row => !row[4 + fund])) return null;
  return <div className="diff-valuation">
    <div className="row-between wrap">
      <strong>标普500<span> ETF</span> · 估值差异</strong>
      <Link ref={link} className="text-btn" prefetch={false} href="/etf?code=513500.SH#disclosure" onClick={e => {
        if (!e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && e.button === 0) {
          history.replaceState({ ...history.state, valuationReturn: e.currentTarget.getBoundingClientRect().top }, "");
        }
      }}>行情与公告<ArrowRight/></Link>
    </div>
    <p>{basis.day} 场内收盘 {number(basis.close, 3)} 元，同日单位净值 {number(basis.nav, 4)} 元，
      相差 {percent(100 * (basis.close / basis.nav - 1))}。</p>
    {dateRows.map((row, i) => {
      const shares = Number(row[4 + fund]);
      const diff = shares * (basis.close - basis.nav);
      return <p key={i}>{i ? "对照" : "当前"}方案当日{shares ? "持有 " + number(shares, 0) + " 份，场内市值" +
        (hundredths(diff) === 0 ? "与净值折算相同。" : "比净值折算" + (diff > 0 ? "高 " : "低 ") +
          number(Math.abs(diff)) + " 元，占该组合资产的 " + number(100 * Math.abs(diff) / row[EQUITY]) + "%。")
        : "未持有。"}</p>;
    })}
    <p className="footnote">{basis.source}收盘价与同花顺单位净值的估值时点不同。
      仅作事后对照，不能当作实时溢价。上表按场内价格计算，不再加减此差额。</p>
  </div>;
}

export default function LabDifference({ run, other, swap, canCompareStarts, data, basis }: Valuation & {
  swap: () => void; canCompareStarts: boolean;
}) {
  const [open, setOpen] = useView(run.params.region ? "region-difference" : "lab-difference", false);
  const s = run.stats, ref = other.stats;
  const profit = hundredths(s.profit), reference = hundredths(ref.profit);
  const gap = profit - reference;
  const dd = hundredths(s.drawdown_pct) - hundredths(ref.drawdown_pct);
  const left = parts(run).map(hundredths), right = parts(other).map(hundredths);
  const rows = labels.map((label, i) => ({ label, a: left[i], b: right[i], delta: left[i] - right[i] }));
  const max = Math.max(1, ...rows.map(r => Math.abs(r.delta)));
  const residual = gap - rows.reduce((total, item) => total + item.delta, 0);
  return <details className="lab-difference" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <span className="diff-lead">比对照</span>
      <span className="diff-summary">
        <strong className={direction(gap)}>{profitText(profit, reference)}</strong>
        <span>{dd ? "回撤" + (dd > 0 ? "小 " : "大 ") + number(Math.abs(dd) / 100) + " 个百分点" : "回撤相同"}</span>
      </span>
      <span className="diff-more"><span>盈亏拆解</span><ChevronDown aria-hidden/></span>
    </summary>
    <div className="diff-body">
      <div className="diff-pair">
        <div><span>当前</span><strong>{planName(run.params)}</strong></div>
        <div><span>对照</span><strong>{planName(other.params)}</strong></div>
        <button type="button" className="button" onClick={swap}><ArrowLeftRight/>互换方案</button>
      </div>
      <p className="footnote">{s.start} 至 {s.end}，两组各投入 {number(s.invested, 0)} 元。以下金额均为元，差额为当前减对照。</p>
      <div className="diff-table" role="table" aria-label="盈亏差额来源（元）">
        <div role="row" className="diff-labels">
          {["来源", "当前", "对照", "相差"].map(text => <span role="columnheader" key={text}>{text}</span>)}
        </div>
        {[...rows, { label: "扣费盈亏", a: profit, b: reference, delta: gap }].map(({ label, a, b, delta }, i) => (
          <div role="row" key={label} className="diff-source">
            <span role="rowheader">{label}</span>
            <span role="cell"><span aria-hidden>当前 </span>{signed(a)}</span>
            <span role="cell"><span aria-hidden>对照 </span>{signed(b)}</span>
            <span role="cell" className={direction(delta)}>
              {i < rows.length && <i aria-hidden><i style={{ width: (50 * Math.abs(delta) / max) + "%",
                [delta < 0 ? "right" : "left"]: "50%" }}/></i>}
              {signed(delta)}
            </span>
          </div>
        ))}
      </div>
      <p className="footnote">基金盈亏包括价差和分红。交易成本为负数，费用越低，扣费后盈亏越高。
        {residual !== 0 && "各项取到分后，合计与总差额相差 " + Math.abs(residual) + " 分。"}
      </p>
      {(s.above_five > 0 || ref.above_five > 0) && <p className="footnote warning">
        当前方案有 {s.above_five} 笔、对照有 {ref.above_five} 笔模拟成交超过当日成交额的 5%，开盘未必能足额成交。
      </p>}
      <ValuationCheck run={run} other={other} data={data} basis={basis}/>
      <div className="row-between wrap diff-actions">
        <button type="button" className="text-btn" onClick={() => saveDifference(run, other)}><Download/>导出盈亏差额</button>
        {canCompareStarts && <button type="button" className="text-btn" onClick={showStarts}>换个起点比较<ArrowRight/></button>}
      </div>
    </div>
  </details>;
}
