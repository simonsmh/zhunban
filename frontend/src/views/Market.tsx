"use client";

import { useSearchParams } from "next/navigation";
import Link from "@/components/WorkspaceLink";
import { Suspense, useMemo, useState } from "react";
import { ChevronRight, ShieldCheck } from "lucide-react";
import { useMarket } from "@/components/MarketProvider";
import { Heading, Message, Refresh, Segments } from "@/components/Investing";
import { EmotionGauge } from "@/components/EmotionGauge";
import { LocalKlineChart } from "@/components/LocalKlineChart";
import { direction, localTime, number, percent } from "@/lib/investing";
import { useView } from "@/lib/resource";
import type { KlineResponse, MarketBreadth, MarketOverview } from "@/lib/types";
import { fmtCurrency, fmtNumber } from "@/lib/format";

export default function MarketPage() {
  return <Suspense fallback={<Message text="同步指数…" />}><IndexSelection /></Suspense>;
}

function IndexSelection() {
  const index = useSearchParams().get("index") || "";
  return <Market key={index} initial={index} />;
}

const markets: Record<string,string> = { all:"全市场",sh:"沪市",sz:"深市",bj:"北交所",gem:"创业板",star:"科创板",hs300:"沪深300" };
function binName(i: number) {
  return i === 0 ? "低于 −9%" : i === 20 ? "不低于 10%" : (i-10) + "% 至 " + (i-9) + "%";
}
function Breadth({ point }: { point: MarketBreadth }) {
  const [stored, select] = useView("breadth","all");
  const [index, focus] = useState<number | null>(null);
  const key = point.markets[stored] ? stored : "all";
  const group = point.markets[key];
  const maximum = Math.max(1, ...group.bins);
  const options = Object.entries(markets).filter(([m]) => !!point.markets[m]);
  return <section className="panel list-panel census">
    <div className="row-between wrap">
      <h2>涨跌分布</h2>
      <Segments value={key} set={select} items={options} label="分布市场" />
    </div>
    <div className="tools">
      <span>上涨 <b className="positive">{number(group.up,0)}</b></span>
      <span>下跌 <b className="negative">{number(group.down,0)}</b></span>
      <span>平盘 <b>{number(group.flat,0)}</b></span>
      <span>缺数 <b>{number(group.unknown,0)}</b></span>
      <span className="muted">{point.date} {point.close ? "收盘" : localTime(point.captured_at)} · {group.total} 只</span>
    </div>
    <div className="bins" aria-label="涨跌幅区间及股票数" onPointerLeave={() => focus(null)}>
      {group.bins.map((n,i) =>
        <button key={i} type="button" className={i < 10 ? "negative" : "positive"}
          aria-label={binName(i) + "，" + n + " 只"} onFocus={() => focus(i)} onBlur={() => focus(null)}
          onPointerEnter={() => focus(i)} onClick={() => focus(i)}>
          <i style={{ height:n ? Math.max(n / maximum * 100,.8) + "%" : 0 }}>
            <strong>{n}</strong>
          </i>
          <small>{i === 0 ? "＜−9" : i === 20 ? "≥10" : i-10}</small>
        </button>)}
    </div>
    <div className="row-between wrap">
      <span className="footnote" role="status">{index === null ? "每格 1 个百分点，左闭右开。平盘计入 0% 至 1% 档。" :
        binName(index) + " · " + number(group.bins[index],0) + " 只"}</span>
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

function Market({ initial }: { initial: string }) {
  const { overview: market, apiError, refreshOverview } = useMarket();
  const [prior, save] = useView("index","000001");
  const [picked, choose] = useState(initial || prior);
  const snapshot = useMemo(() => snapshotFor(market), [market]);
  if (!market) return <section className="panel"><Message text={apiError || "正在同步市场数据…"} action={apiError ? refreshOverview : undefined} /></section>;
  const active = market.indices.find(i => i.code === picked) || market.indices[0];
  const veto = market.risk.risk_p0_veto;
  const closed = market.risk.cycle_label === "非交易时段";
  const trades = market.trade_summary;
  const sample = market.yesterday_lu_sample;
  return <div className="stack market">
    <Heading title="市场情绪" subtitle={(market.trade_date || "日期待核实") + " · " + (closed ? "休市" : market.freshness_tag)}>
      <Refresh run={refreshOverview} />
    </Heading>
    <section className="panel strip indices">
      {market.indices.map(idx => <button key={idx.code} aria-pressed={idx.code === active.code}
        onClick={() => { choose(idx.code); save(idx.code); }}>
        <span>{idx.name}</span><div><b>{number(idx.price)}</b>
          <strong className={direction(idx.pct_change)}>{percent(idx.pct_change)}</strong></div>
      </button>)}
      <div><span>两市成交额</span><div><b>{number(market.turnover_trillion)} <small>万亿</small></b></div></div>
    </section>
    <div className="overview-grid">
      <section className="panel list-panel market-chart">
        <LocalKlineChart
          code={active.code} title={active.name} isIndex scenarioKey={market.scenario}
          observedAt={market.observed_at} marketDay={market.trade_date}
          intradaySnapshot={active.code === "000001" ? snapshot : undefined}
          waitForIntradaySnapshot={active.code === "000001" && market.freshness_tag === "初始化中"}
          defaultPeriod="intraday" height={285} />
        <p className="footnote">{market.data_source_label} · 服务更新 {localTime(market.observed_at, true)}，北京时间</p>
      </section>
      <section className="panel analysis-panel">
        <div className="row-between wrap">
          <h2><ShieldCheck />短线风控</h2>
          <span className={veto && !closed ? "tag" : "tag neutral"}>{closed ? "休市 · 暂停信号" : veto ? "P0 已锁定" : "P0 放行"}</span>
        </div>
        <EmotionGauge temp={market.emotion_temp} cycleCode={market.risk.cycle_code} cycleLabel={market.risk.cycle_label}
          missingInputs={missingTemperatureInputs(market)} />
        <dl className="facts">
          <div><dt>总仓位上限</dt><dd>{market.risk.total_pos_cap}%</dd></div>
          <div><dt>{market.account ? "有效单票上限" : "市场单票上限"}</dt>
            <dd>{market.account?.effective_single_cap ?? market.risk.single_pos_cap}%</dd></div>
        </dl>
        <p className="footnote">{market.risk.strategy_advice}</p>
        <Link className="text-btn" href="/watchlist">{market.plan_date ? market.plan_date + " 预案" : "查看预案"}
          {market.private_account && " · 已核验 " + market.auction_valid_count + "/" + market.auction_total_count}<ChevronRight /></Link>
      </section>
    </div>
    <section className="panel market-numbers">
      <dl className="facts">
        <div><dt>涨停 / 跌停（非 ST）</dt><dd><span className="positive">{number(market.limit_up_count,0)}</span> / <span className="negative">{number(market.limit_down_count,0)}</span></dd></div>
        <div><dt>封板率 / 炸板率</dt><dd>{market.seal_rate == null ? "—" : number(market.seal_rate,1)+"%"} / {market.broken_rate == null ? "—" : number(market.broken_rate,1)+"%"}</dd></div>
        <div><dt>最高连板 / 连板股</dt><dd>{number(market.max_streak,0)} 板 / {number(market.streak_2plus_count,0)} 家</dd></div>
        <div><dt>{sample && sample.total > sample.required ? "昨涨停样本平均溢价" : "昨涨停平均溢价"}</dt><dd className={direction(market.yesterday_lu_avg_pct)}>{percent(market.yesterday_lu_avg_pct)}</dd></div>
        <div title={market.big_loss_definition}><dt>大幅回落</dt><dd>{number(market.big_loss_count,0)} 家</dd></div>
      </dl>
      {sample && <p className="footnote mt-3">
        {sample.day} 涨停股{sample.total > sample.required
          ? `共 ${sample.total} 只，按来源封板时间取前 ${sample.required} 只` : ""}
        {" · "}{sample.source}报价已核对 {sample.received}/{sample.required}
        {sample.received < sample.required
          ? " · 样本不齐，暂停计算溢价和大幅回落"
          : <> · 跌幅至少 5% 的占比 {fmtNumber(market.yesterday_lu_big_loss_ratio, 2, "%")}
            {sample.oldest && <> · 最早报价 <time dateTime={sample.oldest}>
              {new Date(sample.oldest).toLocaleString("zh-CN", {
                timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit",
                minute: "2-digit", second: "2-digit", hourCycle: "h23",
              })}</time></>}</>}
      </p>}
    </section>
    {market.breadth ? <Breadth point={market.breadth} /> :
      <section className="panel"><div className="row-between wrap"><h2>涨跌家数</h2>
        <span>上涨 {number(market.up_count,0)} · 下跌 {number(market.down_count,0)}</span></div>
        <p className="footnote">全市场分布暂未核实，缺少的行情留空。</p></section>}
    <section className="panel list-panel">
      <div className="row-between wrap"><h2>连板梯队</h2><span className="muted">{market.top_sector_source}
        {market.top_sector && " · 领先板块 " + market.top_sector + " · " + number(market.top_sector_count,0) + " 家涨停"}</span></div>
      {market.ladder.length ? market.ladder.map(tier => <div className="ladder" key={tier.streak}>
        <strong>{tier.streak} 板</strong>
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
