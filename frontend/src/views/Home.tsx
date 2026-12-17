"use client";

import { useMemo } from "react";
import { BriefcaseBusiness, Calculator, ChevronRight, ShieldCheck, Zap } from "lucide-react";
import Link from "@/components/WorkspaceLink";
import { GroupTable, Heading, Message, PricePanel, Refresh, Segments } from "@/components/Investing";
import { useMarket, useSession } from "@/components/MarketProvider";
import { direction, localTime, number, percent, type FundChart, type News } from "@/lib/investing";
import { useBoard } from "@/lib/board";
import { fundChartKey } from "@/lib/fundCharts";
import { groupHeadlines, sourceCount, sourceLabel } from "@/lib/headlines";
import { funds as assetNames, symbols } from "@/lib/lab";
import { useResource, useView } from "@/lib/resource";
import { entryLabels, entryState } from "@/lib/dataStatus";

const labels = ["上证指数", "深证成指", "创业板指"];
const assets = symbols.map((code,i) => [code,assetNames[i]] as const);

export default function Home() {
  const { overview, refreshOverview } = useMarket();
  const { data: session } = useSession();
  const market = overview ?? session?.home?.market;
  const showFunds = Boolean(session?.public_market || session?.strategies.includes("long"));
  const funds = useBoard(showFunds);
  const feed = useResource<News>("/api/news", 60000);
  const board = funds.data ?? session?.home?.funds;
  const [code, select] = useView("dashboard-asset", symbols[0]);
  const selected = board && ("items" in board ? board.items.find(row => row.thscode === code) :
    board.row.thscode === code ? board.row : undefined);
  const isAnchor = code === board?.anchor.thscode;
  const key = !isAnchor && selected && funds.data ? fundChartKey(selected, funds.data) : "";
  const detail = useResource<FundChart>(key, 600000);
  const chart = isAnchor ? board?.anchor : detail.data?.thscode === code ? detail.data : undefined;
  const date = market?.trade_date || board?.date;
  const risk = market?.risk;
  const state = risk ? entryState(risk, market?.entry_status) : null;
  const status = state !== null && state !== "open" ? entryLabels[state] : risk?.cycle_label || "等待行情";
  const messages = feed.data?.items;
  const initial = session?.home?.headlines;
  const headlines = useMemo(() => {
    // The lightweight first response lacks full summaries and risk tags.
    if (!messages) return initial?.map(item => ({ item, note: "" }));
    return groupHeadlines(messages).filter(row => row.item.priority === 2).slice(0, 3).map(({ item, related }) => {
      const count = sourceCount(item);
      return { item, note: related ? " · 2 条相近报道" : count > 1 ? " 等 " + count + " 家" : "" };
    });
  }, [messages, initial]);
  const label = market?.freshness_tag === "非今日快照" && board?.date === date && board?.slot === "15:00"
    ? "收盘行情" : market?.freshness_tag;
  const stale = Object.values(feed.data?.sources ?? session?.home?.sources ?? {}).filter(s => s.stale).length;
  return (
    <div className="stack dashboard">
      <Heading title="策略总览" subtitle={date ? <><time>{date}</time><span>{label || "最近快照"}</span></> : "正在同步行情"}>
        <div className="tools home-tools">
          {session?.strategies.includes("short") && <Link href="/portfolio" className="button"><BriefcaseBusiness/>我的持仓</Link>}
          {showFunds && <Link href="/lab" className="button primary"><Calculator/>试算组合收益</Link>}
          <Refresh run={() => Promise.all([refreshOverview(), funds.refresh(), feed.refresh(), detail.refresh()])} />
        </div>
      </Heading>

      <section className="panel strip indices" aria-label="大盘指数" title={market?.data_source_label}>
        {labels.map((name, i) => {
          const idx = market?.indices[i];
          return <Link prefetch={false} href={`/market?index=${idx?.code || "000001"}`} key={name}>
            <span>{name}</span><div><b>{number(idx?.price)}</b>
              <strong className={direction(idx?.pct_change)}>{percent(idx?.pct_change)}</strong></div>
          </Link>;
        })}
        <div><span>两市成交额</span><div><b>{number(market?.turnover_trillion)} <small>万亿</small></b></div></div>
      </section>

      <div className={showFunds ? "overview-grid" : "stack"}>
        {showFunds && <PricePanel chart={chart} row={selected}
          picker={<div className="home-assets"><Segments label="查看组合中的基金" items={assets} value={code} set={select}/></div>}
          loading={!chart && !detail.error && !funds.error && (!funds.data || !!selected)}
          status={detail.error || funds.error || board?.error || (board?.stale ? "历史快照 · 等待交易日核验" :
            board?.date && (board.date !== date || board.slot !== "15:00") ? `${board.date} ${board.slot} · 图为已收盘日线` : null)} />}
        <section className="panel flashes">
          <div className="row-between">
            <h2><Zap />快讯</h2><Link prefetch={false} href="/news" className="text-btn">查看全部<ChevronRight /></Link>
          </div>
          {feed.error && <small className="warning">{feed.error}</small>}
          {!feed.error && stale > 0 && <Link prefetch={false} href="/news" className="warning">{stale} 个快讯源采集间隔过长，消息可能不全</Link>}
          {headlines?.length ? <ol className="timeline">{headlines.map(({ item, note }) => (
            <li key={item.id}>
              <Link prefetch={false} href={`/news?event=${item.id}`}>
                <span><time>{localTime(item.published_at)}</time> · {sourceLabel(item.source_name)}{note}
                  {item.important && <em>重要</em>}</span>
                <strong>{item.title}</strong>
              </Link>
            </li>
          ))}</ol> : <Message text={feed.data ? "暂无快讯" : "获取快讯…"} />}
        </section>
      </div>

      <section className="panel strip risk-strip">
        <div><h2><ShieldCheck />短线风控</h2><Link prefetch={false} href="/market" className="risk-state">{status}<ChevronRight /></Link></div>
        <div><span>涨停</span><b className="positive">{number(market?.limit_up_count, 0)}</b></div>
        <div><span>跌停</span><b className="negative">{number(market?.limit_down_count, 0)}</b></div>
        <div><span>炸板率</span><b>{market?.broken_rate == null ? "—" : number(market.broken_rate, 1) + "%"}</b></div>
        <div><span>最高连板</span><b>{market?.max_streak == null ? "—" : number(market.max_streak, 0) + "板"}</b></div>
      </section>
      {showFunds && <section className="panel group-panel">
        <div className="row-between"><h2>ETF 分组</h2>
          <Link prefetch={false} href="/etf" className="text-btn">{board ? `${board.covered}/${"items" in board ? board.items.length : board.total} 只已覆盖` : "全部分组"}<ChevronRight /></Link>
        </div>
        {board ? <GroupTable board={board} limit={3} /> : <Message text="读取分组…" />}
      </section>}
      <p className="footnote">{market?.data_source_label}{showFunds && <> · ETF {selected?.source || "等待行情"} ·
        分组按跟踪标的核对，涨跌按成交额加权。{board?.date && `基线 ${board.previous_date} ${board.slot}。`}</>}</p>
    </div>
  );
}
