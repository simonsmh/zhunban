"use client";

import { useSearchParams } from "next/navigation";
import Link from "@/components/WorkspaceLink";
import { memo, Suspense, useEffect, useMemo, useState } from "react";
import { ArrowUp, Bell, ChevronDown, ExternalLink, Search, X } from "lucide-react";
import { useSession } from "@/components/MarketProvider";
import { Heading, Message, Refresh, Segments } from "@/components/Investing";
import { api } from "@/lib/api";
import { groupHeadlines, sourceCount, sourceLabel, type Headline } from "@/lib/headlines";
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
  return <Feed event={Number.isSafeInteger(event) && event > 0 ? event : 0} />;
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
  return <div className="news-source-info">
    {Object.entries(sources).map(([name, s]) => {
      const last = s.last_success ? "上次成功 " + localTime(s.last_success, true) : "首次检查 " + localTime(s.first_check, true);
      const gap = s.gap_since && s.recovered_at ? elapsed(s.gap_since, s.recovered_at) : null;
      return <div key={name} className="tools">
        <b>{name}</b>
        <span>{s.stale ? "采集间隔过长，" + last : !s.ok ? "更新异常，" + last : "检查 " + localTime(s.checked_at)}</span>
        {s.latest && <span>最新发布 {localTime(s.latest, s.latest.slice(0,10) !== s.checked_at.slice(0,10))}</span>}
        {s.gap_since && s.recovered_at && <p className="footnote">上次恢复于 {localTime(s.recovered_at, true)}
          {gap !== null && "，此前采集间隔 " + delayText(gap)}。可能受服务离线、来源或网络影响。</p>}
      </div>;
    })}
    {rows.map(r => <div key={r.name} className="tools"><b>{r.name} · {r.size} 条</b>
      <span>中位数 {delayText(r.median)}</span>
      {r.size >= 10 && <span>90% 在 {delayText(r.p90)} 内</span>}
      <span>至少 5 分钟 {r.delayed} 条</span>
    </div>)}
    <p className="footnote">{rows.length ? "按当前载入的全部快讯统计从发布到采集的时间，含补采，仅计时间记录完整的来源。" :
      "暂无时间记录完整的快讯。"}发布满 5 分钟后仍可查看快讯，停止即时提醒。</p>
  </div>;
}

function ReportDetails({ item, permalink = false }: { item: NewsEventItem; permalink?: boolean }) {
  const sources: NewsEventItem["origins"] = item.origins.length ? item.origins :
    [{name:item.source_name,url:item.origin_url,id:String(item.id),published_at:item.published_at}];
  const lead = "【" + item.title + "】";
  const summary = item.summary?.startsWith(lead) ? item.summary.slice(lead.length) : item.summary;
  return <>
    {summary && summary !== item.title && <p>{summary}</p>}
    {sources.map(o => {
      const delay = item.priority === 2 ? elapsed(o.published_at, o.observed_at) : null;
      return <div className="tools story-source" key={o.name + o.id}>
        <a href={o.url} target="_blank" rel="noopener noreferrer" className="text-btn">{o.name}<ExternalLink /></a>
        {permalink && <Link href={"/news?event=" + item.id} className="text-btn report-link"
          aria-label={"定位" + sourceLabel(o.name) + "的报道"}>定位此条</Link>}
        <span>发布于 {providerTime(o.published_at)}</span>
        {o.observed_at && <span>采集于 {providerTime(o.observed_at)}</span>}
        {delay !== null && <span>相隔 {delayText(delay)}</span>}
      </div>;
    })}
  </>;
}

const Story = memo(function Story({ item, related, selected = false }: Headline & { selected?: boolean }) {
  const [expanded, toggle] = useState(selected);
  const stamp = item.published_at;
  const count = sourceCount(item);
  return <article className="story" data-active={expanded}>
    <button type="button" id={"headline-" + item.id} className="story-title" aria-expanded={expanded}
      aria-labelledby={"meta-" + item.id + " title-" + item.id} aria-describedby={"time-" + item.id} onClick={() => toggle(!expanded)}>
      <time id={"time-" + item.id} dateTime={stamp}>{localTime(stamp)}<small>{stamp.slice(5,10)}</small></time>
      <strong id={"title-" + item.id}>{item.title}</strong>
      <span id={"meta-" + item.id} className="story-meta">
        {item.important && <span className="tag">重要</span>}
        {item.priority === 1 && <span className="tag neutral">公告</span>}
        {item.stock_code && <span>{item.stock_name} {item.stock_code}</span>}
        {item.risk_tags.map(tag => <span key={tag} className="tag">{tag}</span>)}
        <span>{sourceLabel(item.source_name)}</span>
        {related ? <span className="report-note">2 条相近报道</span> : count > 1 && <span>{count} 个来源</span>}
      </span>
      <ChevronDown aria-hidden />
    </button>
    {expanded && <div className="story-detail">
      <ReportDetails item={item} permalink={!!related && !selected} />
      {related && <div className="related-report">
        <strong>{related.title}</strong>
        <ReportDetails item={related} permalink />
      </div>}
    </div>}
  </article>;
});

function Stories({ items, filtered, limit }: { items: NewsEventItem[]; filtered: Headline[]; limit: number }) {
  // Mount after the initial read. Changes in the filters or merged sources are not arrivals.
  const [seen, acknowledge] = useState(() => new Set(items.map(x => x.id)));
  const visible = filtered.slice(0, limit);
  const arrivals = visible.flatMap(({ item, related }) => (related ? [item, related] : [item])
    .filter(report => !seen.has(report.id)).map(report => ({ id: report.id, row: item.id })));
  function showNew() {
    const next = new Set(items.filter(x => seen.has(x.id)).map(x => x.id));
    for (const report of arrivals) next.add(report.id);
    acknowledge(next);
    requestAnimationFrame(() => {
      const first = arrivals[0];
      const headline = document.getElementById("headline-" + first.row);
      if (first.id !== first.row && headline?.getAttribute("aria-expanded") === "false") headline.click();
      headline?.focus({ preventScroll: true });
      headline?.scrollIntoView({ block: "start" });
    });
  }
  return <div className="news-stream">
    <div className="news-arrivals" aria-live="polite">
      {arrivals.length > 0 && <button type="button" className="button" onClick={showNew}>
        <ArrowUp />查看 {arrivals.length} 条新消息
      </button>}
    </div>
    {visible.map(row => <Story key={row.item.id} {...row} />)}
  </div>;
}

function Feed({event}: {event: number}) {
  const [filters, set] = useView<Filters>("feed", { mode:"all", search:"", source:"", limit:30 });
  const [separate, showSeparate] = useView("news-separate-reports", false);
  const [, suggest] = useView("news-alert-keyword", "");
  const { data: session } = useSession();
  const feed = useResource<News>("/api/news");
  const canSubscribe = session?.actions.includes("subscribe");
  const { data: unread } = useResource<{count:number}>(canSubscribe ? "/api/alerts/unread" : "");
  const items = feed.data?.items;
  const pinned = !!event;
  const [status, note] = useState("");
  const groups = useMemo(() => groupHeadlines(items || []), [items]);
  const current = pinned ? groups.find(row => row.item.id === event || row.related?.id === event) : undefined;
  const chosen = current?.item.id === event ? current.item : current?.related;
  const related = current?.item.id === event ? current.related : current?.item;
  const single = useResource<News>(pinned && (items || feed.error) && !chosen ? "/api/news?event_id=" + event : "", 300000);
  const selected = chosen || single.data?.items.find(x => x.id === event);
  const selectedId = selected?.id;
  useEffect(() => {
    if (!selectedId || location.hash) return;
    document.getElementById("headline-" + selectedId)?.focus({ preventScroll: true });
    window.scrollTo({ top: 0, behavior: "instant" });
  }, [selectedId]);
  const sources = useMemo(() => Array.from(new Set(items?.flatMap(x => x.origins.length ?
    x.origins.map(o => o.name) : [x.source_name]))), [items]);
  const outages = Object.entries(feed.data?.sources ?? {}).filter(([, s]) => !s.ok || s.stale);
  const keyword = filters.search.trim();
  const canSuggest = canSubscribe && keyword && Array.from(keyword).length <= 32 && !/[,，、;；]/.test(keyword);
  const query = keyword.normalize("NFKC").toLowerCase();
  const filtering = filters.mode !== "all" || !!filters.search || !!filters.source;
  const pairs = (items?.length ?? 0) - groups.length - (related ? 1 : 0);
  const filtered = useMemo<Headline[]>(() => {
    if (!filtering && !separate) return current ? groups.filter(row => row !== current) : groups;
    // Search and filters always inspect each original report independently.
    return (items || []).filter(x => x !== chosen && x !== related &&
      storyMatches(x, filters.mode) && (!filters.source || (x.origins.length ?
        x.origins.some(s => s.name === filters.source) : x.source_name === filters.source)) &&
      (!query || [x.title, x.summary, x.stock_name, x.stock_code, ...x.risk_tags].join(" ").normalize("NFKC").toLowerCase().includes(query)))
      .map(item => ({ item }));
  }, [filtering, separate, current, groups, items, chosen, related, filters.mode, filters.source, query]);
  const reportCount = filtered.reduce((count, row) => count + (row.related ? 2 : 1), 0);
  function closePinned() {
    if (!pinned) return;
    // Standalone snapshots keep their entire route inside the fragment.
    const offline = location.hash.startsWith("#/news?");
    const url = offline ? new URL(location.hash.slice(1), "https://offline.invalid") : new URL(location.href);
    url.searchParams.delete("event");
    const target = url.pathname + url.search + url.hash;
    if (offline) location.replace("#" + target);
    else window.history.replaceState(null, "", target);
  }
  const change = (patch: Partial<Filters>) => { closePinned(); set({ ...filters, limit:30, ...patch }); };
  const write = session?.actions.includes("write");
  const loaded = !!items;
  useEffect(() => {
    if (!loaded) return;
    function revealSources() {
      if (location.hash !== "#sources") return;
      const info = document.getElementById("sources");
      if (info instanceof HTMLDetailsElement) {
        info.open = true;
        info.scrollIntoView({block: "start"});
      }
    }
    revealSources();
    window.addEventListener("hashchange", revealSources);
    return () => window.removeEventListener("hashchange", revealSources);
  }, [loaded]);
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
    <Heading title="消息中心" subtitle="快讯与个股公告 · 北京时间">
      <div className="news-actions">
        {unread && unread.count > 0 ? <Link className="button inbox-link" href="/alerts#receipts"
          aria-label={unread.count + " 条未读提醒"}><Bell />
          <span>{unread.count > 99 ? "99+" : unread.count} 未读<span>提醒</span></span>
        </Link> : <Link className="button" href="/alerts"><Bell />提醒设置</Link>}
        <Refresh run={reload} busy={feed.busy} />
      </div>
    </Heading>
    {outages.length > 0 && <p className="warning" role="status">
      {outages.map(([name, s]) => name + (s.stale ? "采集间隔过长" : "更新异常")).join("，")}，消息可能不全。
    </p>}
    {(feed.error || status) && <p className={feed.error || status.includes("失败") ? "warning" : "muted"} role="status">{feed.error || status}</p>}
    {pinned && <section className="panel pinned">
      <div className="row-between"><h2>当前消息</h2><button className="text-btn" onClick={closePinned}>收起</button></div>
      {selected ? <Story key={selected.id} item={selected} related={related} selected /> :
        <Message text={single.error || (single.data ? "未找到消息或当前工作区无权查看" : "读取消息…")} />}
    </section>}
    <section className="panel list-panel news-list" aria-label="消息列表">
      <div className="news-filters">
        <Segments label="消息分类" items={tabs} value={filters.mode} set={mode => change({mode})} />
        <div className="news-search">
          <label className="search"><Search /><input aria-label="搜索消息" autoComplete="off" type="search" placeholder="关键词或代码"
            value={filters.search} onChange={e => change({ search:e.target.value })} /></label>
          <select aria-label="消息来源" title={filters.source || "全部来源"} value={filters.source} onChange={e => change({ source:e.target.value })}>
            <option value="">全部来源</option>
            {filters.source && !sources.includes(filters.source) && <option value={filters.source}>{sourceLabel(filters.source)}</option>}
            {sources.map(name => <option key={name} value={name} aria-label={name}>{sourceLabel(name)}</option>)}
          </select>
        </div>
      </div>
      <div className="row-between wrap news-results">
        <div className="tools">
          <span className="footnote" role="status">{items ? (filtering ? "匹配 " : "共 ") + reportCount + " 条" :
            feed.error ? "暂时无法读取消息" : "正在读取消息…"}</span>
          {!filtering && pairs > 0 && <button type="button" className="text-btn"
            title={pairs + " 组相近报道"} onClick={() => showSeparate(!separate)}>
            {separate ? "折叠相近报道" : "逐条显示"}
          </button>}
          {filtering && <button type="button" className="text-btn" onClick={() => change({ mode:"all", source:"", search:"" })}>
            <X />清除筛选
          </button>}
          {canSuggest && <Link className="text-btn" href="/alerts#keywords" onClick={e => {
            // Keep the draft in this workspace's memory, out of the URL and browser history.
            if (!e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey && e.button === 0) suggest(keyword);
          }}><Bell />关键词提醒</Link>}
        </div>
        {feed.data && <details className="news-diagnostics" id="sources">
          <summary aria-label="查看采集延迟"><span><span className="diagnostic-prefix">查看</span>采集延迟</span><ChevronDown /></summary>
          <SourceDelay {...feed.data} />
        </details>}
      </div>
      {items && <Stories items={items} filtered={filtered} limit={filters.limit} />}
      {items && !filtered.length && <Message text={filters.mode === "announce" && !query && !filters.source ?
        session?.strategies.includes("short") ? "最近消息中没有与当前预案和持仓相关的公告" : "在线工作台可查看预案和持仓相关公告" :
        filtering ? "没有匹配的消息，请更换关键词或清除筛选。" : "暂无消息"} />}
      {filtered.length > filters.limit && <button className="button more" onClick={() => set({...filters,limit:filters.limit+40})}>
        加载更多</button>}
      <p className="footnote">最多显示最近 250 条消息，按北京时间倒序排列。同日同标题合并来源。相近报道可展开核对原文，筛选时逐条显示。重要标记来自消息源或风险关键词，风险标签仅供筛选，详情以原文为准。</p>
    </section>
  </div>;
}
