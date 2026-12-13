"use client";

import { ChevronRight, ShieldCheck, Zap } from "lucide-react";
import Link from "@/components/WorkspaceLink";
import { GroupTable, Heading, Message, PricePanel, Refresh } from "@/components/Investing";
import { useMarket, useSession } from "@/components/MarketProvider";
import { direction, localTime, number, percent, type News } from "@/lib/investing";
import { useBoard } from "@/lib/board";
import { useResource } from "@/lib/resource";

const labels = ["上证指数", "深证成指", "创业板指"];

export default function Home() {
  const { overview, refreshOverview } = useMarket();
  const { data: session } = useSession();
  const market = overview ?? session?.home?.market;
  const showFunds = Boolean(session?.public_market || session?.strategies.includes("long"));
  const funds = useBoard(showFunds);
  const feed = useResource<News>("/api/news", 60000);
  const board = funds.data ?? session?.home?.funds;
  const anchor = board && ("items" in board ? board.items.find(row => row.thscode === board.anchor.thscode) : board.row);
  const date = market?.trade_date || board?.date;
  const risk = market?.risk;
  const closed = risk?.cycle_label === "非交易时段";
  const status = closed ? "休市 · 暂停信号" : risk?.risk_p0_veto ? "防守 · 暂停信号" : !risk ? "等待行情" : risk.cycle_label;
  const headlines = feed.data?.items.filter(x => x.priority === 2).slice(0, 3) ?? session?.home?.headlines;
  const label = market?.freshness_tag === "非今日快照" && board?.date === date && board?.slot === "15:00"
    ? "收盘行情" : market?.freshness_tag;
  const stale = Object.values(feed.data?.sources ?? session?.home?.sources ?? {}).filter(s => s.stale).length;
  return (
    <div className="stack dashboard">
      <Heading title="策略总览" subtitle={date ? `${date}  ·  ${label || "最近快照"}` : "正在同步行情"}>
        <Refresh run={() => Promise.all([refreshOverview(), funds.refresh(), feed.refresh()])} />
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
        {showFunds && <PricePanel chart={board?.anchor} row={anchor} loading={!board}
          status={funds.error || board?.error || (board?.stale ? "历史快照 · 等待交易日核验" :
            board?.date && (board.date !== date || board.slot !== "15:00") ? `${board.date} ${board.slot} · 图为已收盘日线` : null)} />}
        <section className="panel flashes">
          <div className="row-between">
            <h2><Zap />快讯</h2><Link prefetch={false} href="/news" className="text-btn">查看全部<ChevronRight /></Link>
          </div>
          {feed.error && <small className="warning">{feed.error}</small>}
          {!feed.error && stale > 0 && <Link prefetch={false} href="/news" className="warning">{stale} 个快讯源采集间隔过长，消息可能不全</Link>}
          {headlines?.length ? <ol className="timeline">{headlines.map(item => (
            <li key={item.id}>
              <Link prefetch={false} href={`/news?event=${item.id}`}>
                <span><time>{localTime(item.published_at)}</time> · {item.source_name.split(" ")[0]}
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
      <p className="footnote">{market?.data_source_label}{showFunds && <> · ETF {anchor?.source || "等待行情"} ·
        分组按跟踪标的核对，涨跌按成交额加权。{board?.date && `基线 ${board.previous_date} ${board.slot}。`}</>}</p>
    </div>
  );
}
