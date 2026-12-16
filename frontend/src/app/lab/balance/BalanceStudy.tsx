"use client";

import { useMemo, useRef } from "react";
import { useSearchParams } from "next/navigation";
import { ArrowLeftRight, ChevronRight, ChevronUp } from "lucide-react";
import Link from "@/components/WorkspaceLink";
import { Heading, Segments, SeriesChart } from "@/components/Investing";
import { number, type Point } from "@/lib/investing";
import { plans, scenarios, selection, summarize, type Chart, type Plan } from "@/lib/balanceStudy";
import study from "@/data/balance-20261214.json";
import "./balance.css";

const { dates, capital, commissionBp, minimum, slippageBp, lot, symbols } = study;
const funds = ["沪深300", "标普500", "纳斯达克100", "恒生指数", "黄金", "5 年国债"];
const colors = ["#254fd2", "#7960ba", "#00859a", "#bf5072", "#b8750e", "#00867c"];
const charts = [["nav", "净值"], ["dd", "回撤"]] as const;
const name = (id: Plan) => id + " " + scenarios[id].name;
const pct = (n: number) => number(n) + "%";
const amount = (n: number) => number(n / 10000) + " 万元";
const results = new Map(plans.map(id => [id, summarize(dates, study.plans[id].nav, capital)]));
const result = (id: Plan) => results.get(id)!;
const before2026 = (id: Plan) => Math.min(...result(id).dd.slice(0, dates.indexOf("2025-12-31") + 1));
const points = (id: Plan, view: Chart) => result(id)[view].map((v, i): Point => [dates[i], v]);

function Weights({ plan, vs }: { plan: Plan; vs: Plan }) {
  const current = study.plans[plan].weights;
  const other = study.plans[vs].weights;
  return <section className="panel balance-weights" aria-label="两组目标配比">
    <div className="row-between wrap"><h2>目标配比</h2><span className="muted">占总资产</span></div>
    <div className="balance-bars" aria-hidden>
      {[plan, vs].map(id => <div key={id}><b>{id}</b>
        <div>{study.plans[id].weights.map((n, i) => n > 0 &&
          <span key={symbols[i]} style={{ width: n + "%", background: colors[i] }} />)}</div>
      </div>)}
    </div>
    <table aria-label="当前与对照方案的目标权重">
      <thead><tr><th scope="col">境内 ETF</th><th scope="col">{plan} 当前</th><th scope="col">{vs} 对照</th></tr></thead>
      <tbody>{symbols.map((code, i) => <tr key={code} data-diff={current[i] !== other[i]}>
        <th scope="row"><i aria-hidden style={{ background: colors[i] }} />{funds[i]} <small>{code.slice(0, 6)}</small></th>
        <td>{current[i]}%</td><td>{other[i]}%</td>
      </tr>)}</tbody>
    </table>
    <p className="footnote">两组股票目标均为 40%。整手和现金限制会使实际仓位偏离目标。</p>
  </section>;
}

function Trend({ plan, vs, view, change }: {
  plan: Plan; vs: Plan; view: Chart; change: (view: Chart) => void;
}) {
  const line = useMemo(() => points(plan, view), [plan, view]);
  const reference = useMemo(() => points(vs, view), [vs, view]);
  const { peak, trough, worst } = result(plan);
  const loss = view === "dd";
  const title = loss ? "历史回撤" : "组合净值";
  return <section className="panel chart-panel balance-trend" aria-label="历史走势">
    <div className="row-between wrap"><h2>{title}</h2>
      <Segments label="走势图指标" items={charts} value={view} set={change} />
    </div>
    <div className="legend"><span>{name(plan)}</span><span>{name(vs)}</span></div>
    <SeriesChart key={plan + vs + view} axis points={line} comparison={reference}
      label={title + "，" + name(plan) + " 对 " + name(vs) + "，方向键查看每日数据"}
      unit={loss ? "%" : ""} digits={loss ? 1 : 2} precision={loss ? 2 : 4}
      compareLabel={vs + " 对照"} band={loss ? { start: peak, end: trough, bottom: trough } : undefined} />
    <p className="chart-caption">{loss ?
      <>回撤各自从此前收盘高点计算。阴影为 {plan} 从 {dates[peak]} 到 {dates[trough]} 的最大回撤（{pct(worst)}）。</> :
      <>建仓前收盘日 {dates[0]} 设为 1。沿图滑动或用方向键查看同日净值，分红和交易成本已计入。</>}
    </p>
  </section>;
}

function Metrics({ plan, vs }: { plan: Plan; vs: Plan }) {
  const a = result(plan), b = result(vs);
  const delta = a.annual - b.annual, loss = a.worst - b.worst;
  return <div aria-live="polite" aria-atomic="true">
    <dl className="balance-metrics">
      {[
        ["扣费年化", pct(a.annual), pct(b.annual)],
        ["最大回撤", pct(a.worst), pct(b.worst)],
        ["年化波动", pct(a.volatility), pct(b.volatility)],
        ["期末资产", amount(a.ending), amount(b.ending)],
      ].map(([label, value, other]) => <div key={label}>
        <dt>{label}</dt><dd><strong><span className="sr-only">{plan} </span>{value}</strong>
          <small>{vs} 对照 {other}</small></dd>
      </div>)}
    </dl>
    <p className="balance-delta">相比 {name(vs)}，{name(plan)} 的年化{delta > 0 ? "高" : "低"} {number(Math.abs(delta))} 个百分点，
      最大回撤{loss > 0 ? "缩小" : "扩大"} {number(Math.abs(loss))} 个百分点。
      <span>配比变化：{funds.flatMap((label, i) => {
        const diff = study.plans[plan].weights[i] - study.plans[vs].weights[i];
        return diff ? [label + " " + (diff > 0 ? "+" : "") + diff] : [];
      }).join("，")}（百分点）</span>
    </p>
  </div>;
}

function Method() {
  return <details className="panel balance-method">
    <summary>模拟规则与数据来源</summary>
    <p><b>同一笔本金。</b>投入 {number(capital, 0)} 元，不追加、不借款，现金不计息。按上月最后一个交易日收盘权益和价格定目标，
      每手 {lot} 份。本月首个交易日开盘先卖后买，只用原有现金，不动用同日卖款或当日到账分红。</p>
    <p><b>同一套费用。</b>每边佣金万分之 {commissionBp}，最低 {minimum} 元，另计万分之 {slippageBp} 的滑点。
      以人民币未复权场内价格记账；分红除息日计应收，到账再转现金，拆分同步调整份额和估值。期末按收盘价计价，不模拟清仓。</p>
    <p><b>数据范围。</b>原四只 ETF 取自准板组合回测的历史快照；纳指和恒生用腾讯日线，新浪交叉核对。
      两只仅 2016-01-04 收盘价各相差 0.001 元。分红、拆分与已识别的开盘临停按基金公告核对。
      跳过纳指 6 次、标普 1 次月初开盘临停，不在当日补单。没有竞价深度数据，不能保证开盘足额成交。</p>
    <p><b>计算口径。</b>按收盘净值逐日计算回撤；复合年化按实际自然日折算，年化波动为日收益样本标准差乘 √252。
      跨境 ETF 的场内溢价和时差会影响结果。这里展示的是事后选取的固定组合，不是登记后的跟踪结果，也不预测未来。</p>
  </details>;
}

export default function BalanceStudy() {
  const { plan, vs, view } = selection(useSearchParams());
  const top = useRef<HTMLElement>(null);
  function update(next: Plan, compare: Plan, chart = view) {
    const params = new URLSearchParams({ plan: next, vs: compare, view: chart });
    window.history.replaceState(null, "", "?" + params.toString());
  }
  function inspect(id: Plan) {
    update(id, scenarios[id].against);
    top.current?.focus({ preventScroll: true });
    top.current?.scrollIntoView({ block: "start" });
  }
  const options = plans.map(id => <option key={id} value={id}>{name(id)}</option>);
  return <div className="stack balance-study">
    <div className="balance-heading">
      <Link href="/research" aria-label="返回年化研究">年化研究<ChevronRight aria-hidden /></Link>
      <Heading title="股债金试验" subtitle="历史快照 · 非登记策略" />
    </div>
    <section className="panel balance-summary" ref={top} tabIndex={-1} aria-label="方案对照">
      <div className="balance-controls">
        <label>当前方案<select aria-label="当前方案" value={plan}
          onChange={e => {
            const id = e.target.value as Plan;
            update(id, id === vs ? plan : vs);
          }}>{options}</select></label>
        <button className="button" type="button" aria-label="交换两组方案" title="交换两组方案"
          onClick={() => update(vs, plan)}><ArrowLeftRight aria-hidden /></button>
        <label>对照方案<select aria-label="对照方案" value={vs}
          onChange={e => update(plan, e.target.value as Plan)}>
          {plans.filter(id => id !== plan).map(id => <option key={id} value={id}>{name(id)}</option>)}
        </select></label>
        <div className="balance-period"><b>{dates[1]} 至 {dates.at(-1)}</b>
          <span>{capital / 10000} 万元一次投入 · 每月调仓 · {number(dates.length - 1, 0)} 个交易日</span></div>
      </div>
      <Metrics plan={plan} vs={vs} />
    </section>
    <div className="balance-grid">
      <Trend plan={plan} vs={vs} view={view} change={chart => update(plan, vs, chart)} />
      <Weights plan={plan} vs={vs} />
    </div>
    <section className="panel balance-list" aria-label="七组历史结果">
      <div className="row-between wrap"><h2>七组方案</h2><span className="muted">点选方案，查看对应对照</span></div>
      <table aria-label="七种固定配置的扣费年化与最大回撤">
        <thead><tr><th scope="col">方案与对照</th><th scope="col">股票目标（占总资产）</th>
          <th scope="col">黄金 / 国债</th><th scope="col">扣费年化</th><th scope="col">最大回撤</th></tr></thead>
        <tbody>{plans.map(id => {
          const { weights } = study.plans[id];
          const base = scenarios[id].against;
          const stocks = weights.slice(0, 4).flatMap((n, i) => n ? [funds[i] + " " + n + "%"] : []).join(" · ");
          return <tr key={id} data-active={plan === id && vs === base}>
            <th scope="row"><button type="button" aria-label={name(id) + " 对 " + name(base)} onClick={() => inspect(id)}>
              {name(id)} <span>对 {base}</span><ChevronUp aria-hidden /></button></th>
            <td>{stocks}</td><td>{weights[4]}% / {weights[5]}%</td>
            <td>{pct(result(id).annual)}</td><td>{pct(result(id).worst)}</td>
          </tr>;
        })}</tbody>
      </table>
      <div className="balance-notes">
        <p><b>同样是恒生 5%，换出的是谁？</b>D 从 C 的纳指中换出 5 个百分点，F 从 B 的标普中换出 5 个百分点。
          两组的其余目标配比不同，不能把年化差异都归给恒生。</p>
        <p><b>减金增债的效果集中在 2026 年。</b>如果只算到 2025 年底，C 和 G 的最大回撤分别为 {pct(before2026("C"))} 和 {pct(before2026("G"))}。
          全期回撤变小，不代表未来亏损有上限。</p>
      </div>
    </section>
    <Method />
    <p className="footnote">本页仅切换已回测的固定方案，不读取个人持仓，不更改原回测设置、账本或登记策略。历史结果不构成投资建议。</p>
  </div>;
}
