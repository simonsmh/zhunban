"use client";

import { useSearchParams } from "next/navigation";
import Link from "@/components/WorkspaceLink";
import { Suspense, useMemo, useState, type KeyboardEvent } from "react";
import { ChevronRight, ShieldAlert, ShieldCheck, ShieldMinus } from "lucide-react";
import { useMarket } from "@/components/MarketProvider";
import { Heading, Message, Refresh, Segments } from "@/components/Investing";
import { EmotionGauge } from "@/components/EmotionGauge";
import { LocalKlineChart } from "@/components/LocalKlineChart";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { direction, localTime, number, percent } from "@/lib/investing";
import { useView } from "@/lib/resource";
import type { KlineResponse, MarketBreadth, MarketOverview } from "@/lib/types";
import { fmtCurrency } from "@/lib/format";
import { entryLabels, entryState } from "@/lib/dataStatus";

export default function MarketPage() {
  return <Suspense fallback={<Message text="同步指数…" />}><Market /></Suspense>;
}

const markets: Record<string,string> = { all:"全市场",sh:"沪市",sz:"深市",bj:"北交所",gem:"创业板",star:"科创板",hs300:"沪深300" };
function binName(i: number) {
  return i === 0 ? "涨跌幅 < −9%" : i === 20 ? "涨跌幅 ≥ 10%" : (i - 10) + "% ≤ 涨跌幅 < " + (i - 9) + "%";
}
function Breadth({ point }: { point: MarketBreadth }) {
  const [stored, select] = useView("breadth","all");
  const [index, focus] = useState<number | null>(null);
  const key = point.markets[stored] ? stored : "all";
  const group = point.markets[key];
  const maximum = Math.max(1, ...group.bins);
  const options = Object.entries(markets).filter(([m]) => !!point.markets[m]);
  // Keep all intervals reachable with one Tab stop, including the tails on small screens.
  function navigate(event: KeyboardEvent<HTMLButtonElement>, slot: number) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    let next = slot;
    switch (event.key) {
      case "Home": next = 0; break;
      case "End": next = group.bins.length - 1; break;
      case "ArrowLeft": next--; break;
      case "ArrowRight": next++; break;
      case "Escape": focus(null); break;
      default: return;
    }
    event.preventDefault();
    if (next !== slot) event.currentTarget.parentElement?.querySelectorAll("button")[next]?.focus();
  }
  return <section className="panel list-panel census" id="market-breadth" aria-label="涨跌分布">
    <div className="row-between wrap">
      <h2>涨跌分布</h2>
      <span className="footnote">{point.date} {point.close ? "收盘" : localTime(point.captured_at)} · {number(group.total,0)} 只 · 仅供复盘</span>
      <Segments value={key} set={m => { select(m); focus(null); }} items={options} label="分布市场" />
    </div>
    <div className="tools">
      <span>上涨 <b className="positive">{number(group.up,0)}</b></span>
      <span>下跌 <b className="negative">{number(group.down,0)}</b></span>
      <span>平盘 <b>{number(group.flat,0)}</b></span>
      <span>缺数 <b>{number(group.unknown,0)}</b></span>
    </div>
    <div className="bins" role="group" aria-label="涨跌幅区间及股票数，左右方向键逐档查看"
      onPointerLeave={event => { if (event.pointerType === "mouse") focus(null); }}
      onPointerMove={event => {
        if (event.pointerType === "mouse" || !event.isPrimary || !event.buttons) return;
        const box = event.currentTarget.getBoundingClientRect();
        const slot = Math.floor((event.clientX - box.left) / box.width * group.bins.length);
        focus(Math.max(0, Math.min(group.bins.length - 1, slot)));
      }}>
      {group.bins.map((n,i) =>
        <button key={i} type="button" className={i < 10 ? "negative" : "positive"}
          tabIndex={i === (index ?? 10) ? 0 : -1} data-current={i === index}
          onKeyDown={event => navigate(event, i)}
          aria-label={binName(i) + "，" + n + " 只"} onFocus={() => focus(i)} onBlur={() => focus(null)}
          onPointerEnter={event => { if (event.pointerType === "mouse") focus(i); }}
          onPointerDown={() => focus(i)} onPointerCancel={() => focus(null)}
          onClick={event => { if (!event.detail) focus(i); }}>
          <i style={{ height:n ? Math.max(n / maximum * 100,.8) + "%" : 0 }}>
            {i === 10 && n > 0 && <span className="flat-fill" style={{ height: group.flat / n * 100 + "%" }} />}
            <strong>{n}</strong>
          </i>
          <small>{i === 0 ? "＜−9" : i === 20 ? "≥10" : i-10}</small>
        </button>)}
    </div>
    <div className="row-between wrap breadth-caption">
      <span className="footnote" role="status">{index === null ? "每格 1 个百分点，含下限、不含上限。灰色为平盘。" :
        <b>{binName(index)} · {number(group.bins[index],0)} 只{index === 10 && "（含平盘 " + number(group.flat,0) + " 只）"}</b>}</span>
      <span className="footnote">{point.source} · {point.pages} 页合并{point.checked.length ? " · " + point.checked.length + " 只日线抽查" : " · 盘中约半小时采样"}</span>
    </div>
  </section>;
}

// Use the same eight inputs required by calc_emotion_temperature. A zero is a real value.
function missingTemperatureInputs(market: MarketOverview) {
  const fields: [number | null, string][] = [
    [market.up_count, "上涨家数"], [market.down_count, "下跌家数"],
    [market.seal_rate, "封板率"], [market.max_streak, "最高连板"],
    [market.streak_2plus_count, "连板家数"], [market.yesterday_lu_avg_pct, "昨涨停平均溢价"],
    [market.limit_down_count, "跌停家数"], [market.big_loss_count, "大幅回落家数"],
  ];
  return fields.filter(([value]) => value == null).map(([, name]) => name);
}

function snapshotFor(market: MarketOverview | null): KlineResponse | undefined {
  if (!market?.intraday_source || !market.intraday_series?.length) return;
  const points = market.intraday_series.flatMap(({ label, value, vwap, volume }) =>
    label && vwap != null && volume != null ? [{ time: label, price: value, vwap, volume }] : []);
  if (!points.length) return;
  return {
    code:"000001", name:"上证指数", period:"intraday", source:market.intraday_source, trade_date:market.trade_date,
    status:"OK", prev_close:market.intraday_prev_close ?? null, limit_up_price:null, bars:[], intraday:points,
  };
}

function RiskPanel({ market, closed }: { market: MarketOverview; closed: boolean }) {
  const { risk, account, auction_total_count: plans, auction_valid_count: valid } = market;
  const state = entryState(risk, market.entry_status);
  const locked = state !== "closed" && state !== "open";
  const RiskIcon = state === "open" ? ShieldCheck : state === "p0_veto" ? ShieldAlert : ShieldMinus;
  const reasons = locked ? risk.veto_reasons : [];
  const advice = risk.strategy_advice;
  const separateAdvice = advice && !reasons.includes(advice);
  return <section className="panel analysis-panel market-risk" aria-label="短线风控">
    <div className="row-between wrap">
      <h2><RiskIcon aria-hidden />短线风控</h2>
      <span role="status" className="market-status" data-locked={locked && !closed}>
        {entryLabels[state]}
      </span>
    </div>
    {!closed && locked && reasons.length > 0 && <details className="market-warning">
      <summary>暂停开仓信号 · 查看原因</summary>
      {reasons.map(reason => <p key={reason}>{reason}</p>)}
    </details>}
    <div className="market-risk-values">
      <EmotionGauge temp={market.emotion_temp} cycleCode={risk.cycle_code} cycleLabel={risk.cycle_label}
        missingInputs={missingTemperatureInputs(market)} />
      <dl className="facts">
        <div><dt>总仓位上限</dt><dd>{risk.total_pos_cap}%</dd></div>
        <div><dt>{account ? "有效单票上限" : "市场单票上限"}</dt>
          <dd>{Math.min(account?.effective_single_cap ?? risk.single_pos_cap, risk.single_pos_cap)}%</dd></div>
      </dl>
    </div>
    {closed && <p className="market-review">非交易时段，情绪温度仅供复盘。</p>}
    {!closed && separateAdvice && (locked ? (
      <details className="market-advice">
        <summary>查看周期参考（锁定期间不适用）</summary>
        <p>{advice}</p>
      </details>
    ) : <p className="market-advice">{advice}</p>)}
    <Link className="market-plan" href="/watchlist">
      <span>{market.plan_date ? market.plan_date + " 预案" : "查看预案"}</span>
      {market.private_account && plans != null && valid != null &&
        <small>{plans === 0 ? "暂无预案" : "已核验 " + valid + "/" + plans}</small>}
      <ChevronRight aria-hidden />
    </Link>
  </section>;
}

function MarketNumbers({ market }: { market: MarketOverview }) {
  const sample = market.yesterday_lu_sample;
  const incomplete = sample && sample.received < sample.required;
  const partial = sample && sample.total > sample.required;
  return <section className="panel market-numbers" aria-label="涨跌停与连板统计">
    <dl className="facts">
      <div><dt>涨停 / 跌停（非 ST）</dt><dd><span className="positive">{number(market.limit_up_count,0)}</span> / <span className="negative">{number(market.limit_down_count,0)}</span></dd></div>
      <div><dt>封板率 / 炸板率</dt><dd>{market.seal_rate == null ? "—" : number(market.seal_rate,1)+"%"} / {market.broken_rate == null ? "—" : number(market.broken_rate,1)+"%"}</dd></div>
      <div><dt>最高连板 / 连板股</dt><dd>{number(market.max_streak,0)} 板 / {number(market.streak_2plus_count,0)} 家</dd></div>
      <div title={market.big_loss_definition}><dt>大幅回落</dt><dd>{number(market.big_loss_count,0)} 家</dd></div>
      <div><dt>{partial ? "昨涨停样本平均溢价" : "昨涨停平均溢价"}</dt><dd className={direction(market.yesterday_lu_avg_pct)}>{percent(market.yesterday_lu_avg_pct)}</dd></div>
      <div><dt>昨涨停跌幅≥5%占比</dt><dd>{incomplete || market.yesterday_lu_big_loss_ratio == null ? "—" : number(market.yesterday_lu_big_loss_ratio) + "%"}</dd></div>
    </dl>
    {incomplete && <p className="market-warning" role="status">昨涨停样本不齐，暂停计算溢价和大幅回落。</p>}
    <div className="market-sources">
      {sample && <p className="footnote">
        <span>{sample.day} 涨停股{partial ? "共 " + sample.total + " 只，按来源封板时间取前 " + sample.required + " 只" : ""}</span>
        <span>{sample.source}报价已核对 {sample.received}/{sample.required}</span>
        {!incomplete && sample.oldest && <span>最早报价 <time dateTime={sample.oldest}>
          {new Date(sample.oldest).toLocaleString("zh-CN", {
            timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit",
            minute: "2-digit", second: "2-digit", hourCycle: "h23",
          })}</time></span>}
      </p>}
      {market.big_loss_definition && <details className="footnote">
        <summary>大幅回落口径</summary>
        <p>{market.big_loss_definition}</p>
      </details>}
    </div>
  </section>;
}

function BreadthCounts({ market }: { market: MarketOverview }) {
  const summary = market.breadth_summary;
  if (!summary) return !market.breadth && <section className="panel">
    <div className="row-between wrap"><h2>涨跌家数</h2><span>暂无已核验数据</span></div>
  </section>;
  const scope = { sh_sz: "沪深", all_a: "沪深北", provider_a: "A 股（来源口径）" }[summary.scope];
  const stamp = summary.observed_at || summary.received_at;
  const label = summary.status === "fresh" ? "有效实盘" : summary.status === "closed" ? "收盘复盘" : "仅供参考，不用于开仓";
  return <section className="panel list-panel" aria-label="涨跌家数">
    <div className="row-between wrap">
      <h2>涨跌家数</h2>
      <span>上涨 {number(summary.up_count,0)} · 下跌 {number(summary.down_count,0)} · 平盘 {number(summary.flat_count,0)}</span>
    </div>
    <p className="footnote">{summary.label} · {scope} · {summary.day}{" "}
      {summary.status !== "closed" && localTime(stamp, true)} · {label}</p>
  </section>;
}

function Market() {
  const { overview: market, apiError, refreshOverview } = useMarket();
  const [prior, save] = useView("index","000001");
  const linked = useSearchParams().get("index");
  const [offline, setOffline] = useState<{ linked: string | null; code: string }>();
  const picked = offline?.linked === linked ? offline.code : linked || prior;
  const snapshot = useMemo(() => snapshotFor(market), [market]);
  if (!market) return <section className="panel"><Message text={apiError || "正在同步市场数据…"} action={apiError ? refreshOverview : undefined} /></section>;
  const active = market.indices.find(i => i.code === picked) || market.indices[0];
  const closed = market.risk.cycle_label === "非交易时段";
  const trades = market.trade_summary;
  const choose = ([code]: string[]) => {
    if (!code || code === active?.code) return;
    save(code);
    if (window.location.hash.startsWith("#/")) return setOffline({ linked, code });
    const url = new URL(window.location.href);
    url.searchParams.set("index", code);
    window.history.replaceState(null, "", url);
  };
  return <div className="stack market">
    <Heading title="市场情绪" subtitle={<>{market.trade_date || "日期待核实"} <span>· {closed ? "休市" : market.freshness_tag}</span></>}>
      <Refresh run={refreshOverview} />
    </Heading>
    <section className="panel indices market-indices" aria-label="大盘指数与成交额">
      <ToggleGroup className="index-options" aria-label="切换图表指数" spacing={0}
        value={active ? [active.code] : []} onValueChange={choose}>
        {market.indices.map(idx => <ToggleGroupItem key={idx.code} value={idx.code} aria-controls="market-chart">
          <span>{idx.name}</span>
          <b>{number(idx.price)}</b>
          <strong className={direction(idx.pct_change)}>{percent(idx.pct_change)}</strong>
        </ToggleGroupItem>)}
      </ToggleGroup>
      <div className="index-turnover"><span>两市成交额</span><b>{number(market.turnover_trillion)} <small>万亿</small></b></div>
    </section>
    <div className="overview-grid">
      <section className="panel list-panel market-chart" id="market-chart" aria-label="指数走势">
        {active ? <LocalKlineChart
          code={active.code} title={active.name} isIndex scenarioKey={market.scenario}
          observedAt={market.observed_at} marketDay={market.trade_date}
          intradaySnapshot={active.code === "000001" ? snapshot : undefined}
          waitForIntradaySnapshot={active.code === "000001" && market.freshness_tag === "初始化中"}
          defaultPeriod="intraday" height={285} /> :
          <Message text="指数行情暂缺" action={refreshOverview} />}
        <p className="footnote market-source"><span>大盘数据 · {market.data_source_label}</span>
          <span>服务更新 {localTime(market.observed_at, true)}（北京时间）</span></p>
      </section>
      <RiskPanel market={market} closed={closed} />
    </div>
    <MarketNumbers market={market} />
    <BreadthCounts market={market} />
    {market.breadth && <Breadth point={market.breadth} />}
    <section className="panel list-panel">
      <div className="row-between wrap"><h2>连板梯队</h2><span className="muted">{market.top_sector_source}
        {market.top_sector && " · 领先板块 " + market.top_sector + " · " + number(market.top_sector_count,0) + " 家涨停"}</span></div>
      {market.ladder.length ? market.ladder.map(tier => <div className="ladder" key={tier.streak}>
        <strong>{tier.streak} 板<small>{tier.stocks.length} 家</small></strong>
        <div>{tier.stocks.map(s => <span key={s.code}><b>{s.name}</b> <small>{s.code}</small> <small>{s.sector}</small></span>)}</div>
      </div>) : <Message text="当前快照暂无连板明细" />}
    </section>
    {market.private_account && trades && <section className="panel list-panel">
      <div className="row-between wrap"><h2>账户绩效</h2><Link className="text-btn" href="/portfolio">持仓与归因<ChevronRight /></Link></div>
      {trades.total_trades ? <dl className="facts">
        <div><dt>已实现净盈亏</dt><dd>{fmtCurrency(trades.total_net_pnl,true)}</dd></div>
        <div><dt>胜率</dt><dd>{number(trades.win_rate,1)}%</dd></div>
        <div><dt>单笔均盈亏</dt><dd>{fmtCurrency(trades.avg_pnl,true)}</dd></div>
        <div><dt>滚动 20 笔预期收益</dt><dd>{percent(trades.latest_rolling_ev)}</dd></div>
      </dl> : <p className="muted">该账户暂无已结算交易。</p>}
      {trades.sample_warning && trades.total_trades > 0 && <p className="warning">{trades.sample_warning_text}</p>}
    </section>}
  </div>;
}
