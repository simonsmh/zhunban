"use client";

import { useSearchParams } from "next/navigation";
import Link from "@/components/WorkspaceLink";
import { Suspense, useMemo, useState } from "react";
import { Bell, ChevronDown, ExternalLink, Search } from "lucide-react";
import { useSession } from "@/components/MarketProvider";
import { Heading, Message, Refresh, Segments } from "@/components/Investing";
import { api } from "@/lib/api";
import { localTime, type News } from "@/lib/investing";
import { useResource, useView } from "@/lib/resource";
import type { NewsEventItem } from "@/lib/types";

const tabs = [["all","全部"],["important","重要"],["flash","快讯"],["announce","公告"],["risk","风险"]] as const;
type Mode = typeof tabs[number][0];
type Filters = { mode: Mode; source: string; search: string; limit: number };

export default function NewsPage() {
  return <Suspense fallback={<Message text="同步消息…" />}><Query /></Suspense>;
}

function Query() {
  const params = useSearchParams();
  const event = Number(params.get("event"));
  return <Feed key={event} event={Number.isSafeInteger(event) && event > 0 ? event : 0} />;
}

function storyMatches(item: NewsEventItem, mode: Mode) {
  if (mode === "important") return item.important;
  if (mode === "announce") return item.priority === 1;
  if (mode === "flash") return item.priority === 2;
  if (mode === "risk") return !!item.risk_tags.length;
  return true;
}

function providerTime(stamp: string) {
  const time = new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai", month:"2-digit", day:"2-digit",
    hour:"2-digit", minute:"2-digit", second:"2-digit", hourCycle:"h23"});
  return time.format(new Date(stamp));
}

function elapsed(start: string, received?: string) {
  const delta = received ? (Date.parse(received) - Date.parse(start)) / 1000 : NaN;
  return Number.isFinite(delta) && delta >= 0 ? Math.round(delta) : null;
}
function delayText(seconds: number) {
  if (seconds < 60) return seconds + " 秒";
  if (seconds < 3600) return Math.floor(seconds / 60) + " 分 " + seconds % 60 + " 秒";
  return Math.floor(seconds / 3600) + " 小时 " + Math.floor(seconds / 60) % 60 + " 分";
}
function SourceDelay({ items, sources }: News) {
  const rows = useMemo(() => {
    const observed = new Map<string, number[]>();
    for (const item of items) {
      if (item.priority !== 2) continue;
      for (const source of item.origins) {
        const seconds = elapsed(source.published_at, source.observed_at);
        if (seconds === null) continue;
        if (!observed.has(source.name)) observed.set(source.name, []);
        observed.get(source.name)!.push(seconds);
      }
    }
    return Array.from(observed, ([name, values]) => {
      const times = values.sort((a,b) => a - b);
      const size = times.length;
      const mid = Math.floor(size / 2);
      return { name, size, median: Math.round((times[mid] + times[Math.floor((size - 1)/2)]) / 2),
        p90: times[Math.ceil(size * .9) - 1], delayed: times.filter(t => t >= 300).length };
    });
  }, [items]);
  if (!rows.length) return null;
  return <details className="source-delay">
    <summary>查看采集延迟 <ChevronDown /></summary>
    <div>
      {rows.map(r => <div key={r.name}><b>{r.name} · {r.size} 条</b>
        <span>中位数 {delayText(r.median)}</span>
        {r.size >= 10 && <span>90% 在 {delayText(r.p90)} 内</span>}
        <span>至少 5 分钟 {r.delayed} 条</span>
      </div>)}
      {Object.entries(sources).map(([name,s]) => {
        if (!s.gap_since || !s.recovered_at) return null;
        const seconds = elapsed(s.gap_since, s.recovered_at);
        return <p key={name} className="footnote">{name} 上次恢复于 {localTime(s.recovered_at,true)}
          {seconds != null && "，此前采集间隔 " + delayText(seconds)}。可能受服务离线、来源或网络影响。</p>;
      })}
      <p className="footnote">从来源发布到服务采集，按当前载入的全部快讯统计，含补采。只计算时间记录完整的来源。发布满 5 分钟的快讯仍可查看，停止即时提醒。</p>
    </div>
  </details>;
}

function Story({ item, selected = false }: { item: NewsEventItem; selected?: boolean }) {
  const [expanded, toggle] = useState(selected);
  const stamp = item.published_at;
  const source = item.source_name.split(" ")[0];
  const sources: NewsEventItem["origins"] = item.origins.length ? item.origins : [{name:item.source_name,url:item.origin_url,id:String(item.id),published_at:stamp}];
  const lead = "【" + item.title + "】";
  const summary = item.summary?.startsWith(lead) ? item.summary.slice(lead.length) : item.summary;
  return <article className="story" data-active={expanded}>
    <time dateTime={stamp}>{localTime(stamp)}<small>{stamp.slice(5,10)}</small></time>
    <div>
      <button className="story-title" aria-expanded={expanded} onClick={() => toggle(!expanded)}>
        <span>
          <span className="story-meta">{source}
            {item.priority === 1 && <span className="tag neutral">公告</span>}
            {item.stock_code && <span>{item.stock_name} {item.stock_code}</span>}
            {item.important && <span className="tag">重要</span>}
            {item.risk_tags.map(tag => <span key={tag} className="tag">{tag}</span>)}
            {sources.length > 1 && <span>{sources.length} 个来源</span>}
          </span>
          <strong>{item.title}</strong>
        </span>
        <ChevronDown />
      </button>
      {expanded && <div className="story-detail">
        {summary && summary !== item.title && <p>{summary}</p>}
        {sources.map(o => <div className="tools story-source" key={o.name + o.id}>
          <a href={o.url} target="_blank" rel="noopener noreferrer" className="text-btn">{o.name}<ExternalLink /></a>
          <span>发布于 {providerTime(o.published_at)}</span>
          {o.observed_at && <span>采集于 {providerTime(o.observed_at)}</span>}
          {item.priority === 2 && elapsed(o.published_at,o.observed_at) != null &&
            <span>相隔 {delayText(elapsed(o.published_at,o.observed_at)!)}</span>}
        </div>)}
      </div>}
    </div>
  </article>;
}

function Feed({event}: {event: number}) {
  const [filters, set] = useView<Filters>("feed", { mode:"all", search:"", source:"", limit:30 });
  const { data: session } = useSession();
  const feed = useResource<News>("/api/news");
  const { data: unread } = useResource<{count:number}>(session?.actions.includes("subscribe") ? "/api/alerts/unread" : "");
  const items = feed.data?.items;
  const [pinned, pin] = useState(!!event);
  const [status, note] = useState("");
  const chosen = items?.find(item => item.id === event);
  const single = useResource<News>(pinned && items && !chosen ? "/api/news?event_id=" + event : "", 300000);
  const selected = chosen || single.data?.items.find(x => x.id === event);
  const sources = useMemo(() => Array.from(new Set(items?.flatMap(x => x.origins.map(o => o.name)))), [items]);
  const query = filters.search.trim().normalize("NFKC").toLowerCase();
  const filtered = useMemo(() => (items || []).filter(x => (!pinned || x.id !== event) &&
    storyMatches(x, filters.mode) && (!filters.source || x.origins.some(s => s.name === filters.source)) &&
    (!query || [x.title, x.summary, x.stock_name, x.stock_code, ...x.risk_tags].join(" ").normalize("NFKC").toLowerCase().includes(query))),
    [filters.mode, filters.source, query, items, pinned, event]);
  const change = (patch: Partial<Filters>) => { pin(false); set({ ...filters, limit:30, ...patch }); };
  const write = session?.actions.includes("write");
  async function reload() {
    if (write) {
      note("");
      try {
        const result = await api.syncLiveNews();
        note(result.status === "syncing" ? "正在同步消息源" : result.status === "partial"
          ? "部分来源本轮写入失败，稍后自动重试" : "已同步，新增 " + (result.inserted_fast_news + result.inserted_announcements) + " 条");
      } catch { note("消息源同步失败，保留最近记录"); }
    }
    await feed.refresh();
  }

  return <div className="stack news">
    <Heading title="消息中心" subtitle="快讯与自选公告 · 北京时间"><Refresh run={reload} busy={feed.busy} /></Heading>
    <div className="tools status-line">
      {Object.entries(feed.data?.sources ?? {}).map(([name,s]) => {
        const latest = s.latest ? " · 最新发布 " + localTime(s.latest,s.latest.slice(0,10) !== s.checked_at.slice(0,10)) : "";
        const last = s.last_success ? "上次成功 " + localTime(s.last_success, true) : "首次检查 " + localTime(s.first_check, true);
        return <span key={name} className={s.ok && !s.stale ? "" : "outage"}>
          <i />{name} · {s.stale ? "采集间隔过长，" + last : s.ok ? "检查 " + localTime(s.checked_at) + latest : "更新异常，" + last}
        </span>;
      })}
      {unread && unread.count > 0 ? <Link className="text-btn inbox-link" href="/alerts#receipts"><Bell />
        {unread.count} 条未读提醒</Link> : <Link className="text-btn" href="/alerts"><Bell />提醒设置</Link>}
      {feed.data && <SourceDelay {...feed.data} />}
    </div>
    {(feed.error || status) && <p className={feed.error || status.includes("失败") ? "warning" : "muted"} role="status">{feed.error || status}</p>}
    {pinned && <section className="panel pinned">
      <div className="row-between"><h2>当前消息</h2><button className="text-btn" onClick={() => pin(false)}>收起</button></div>
      {selected ? <Story item={selected} selected /> :
        <Message text={single.error || (single.data ? "未找到消息或当前账户无权查看" : "读取消息…")} />}
    </section>}
    <section className="panel list-panel">
      <div className="row-between wrap">
        <Segments label="消息分类" items={tabs} value={filters.mode} set={mode => change({mode})} />
        <div className="tools">
          <label className="search"><Search /><input aria-label="搜索消息" type="search" placeholder="关键词或股票代码"
            value={filters.search} onChange={e => change({ search:e.target.value })} /></label>
          <select aria-label="消息来源" value={filters.source} onChange={e => change({ source:e.target.value })}>
            <option value="">全部来源</option>
            {sources.map(name => <option key={name}>{name}</option>)}
          </select>
        </div>
      </div>
      <div className="row-between wrap">
        <span className="muted">{items ? "匹配 " + filtered.length + " 条 · 点击标题查看原文来源" : "正在读取消息…"}</span>
        {(filters.mode !== "all" || query || filters.source) &&
          <button className="text-btn" onClick={() => change({ mode:"all", source:"", search:"" })}>清除筛选</button>}
      </div>
      {items && !filtered.length ? <Message text={filters.mode === "announce" ?
        session?.strategies.includes("short") ? "最近消息中没有与当前预案和持仓相关的公告" : "在线工作台可查看预案和持仓相关公告" :
        "最近消息中没有匹配记录"} /> : <div>
        {filtered.slice(0,filters.limit).map(item => <Story key={item.id} item={item} />)}
      </div>}
      {filtered.length > filters.limit && <button className="button more" onClick={() => set({...filters,limit:filters.limit+40})}>
        加载更多</button>}
      <p className="footnote">最近 250 条可见消息。同日同标题合并来源。重要标记来自消息源或风险关键词，风险标签只作筛选，详情以原文为准。</p>
    </section>
  </div>;
}
