"use client";

import Link from "next/link";
import { useEffect, useId, useState, type FormEvent } from "react";
import { Bell, Check, ChevronDown, ChevronRight, Plus, Send, Smartphone, Trash2, X } from "lucide-react";
import { useMarket, useSession } from "@/components/MarketProvider";
import { Heading, Message, Refresh, Segments } from "@/components/Investing";
import { api } from "@/lib/api";
import { readAlerts, useResource, refresh, useView } from "@/lib/resource";
import { detectIosNonStandalone, subscribeBrowserWebPush } from "@/lib/push";
import { fmtAlertTime } from "@/lib/format";
import type { AlertHistoryItem, PushSubItem } from "@/lib/types";
import type { News, Session } from "@/lib/investing";

const choices = [
  ["NEWS", "消息与公告"], ["FEED", "快讯采集状态"], ["ETF", "ETF 异动"], ["P0", "P0 市场熔断"], ["P1", "P1 持仓离场"],
  ["P2", "P2 触发确认"], ["P3", "P3 准备预警"], ["RESEARCH", "年化跟踪"], ["FUND_RISK", "研究基金公告"],
] as const;
const channels: Record<string,string> = {
  WECOM:"企业微信", DINGTALK:"钉钉", FEISHU:"飞书", BARK:"Bark", CUSTOM_WEBHOOK:"自定义 Webhook",
};
const delivery: Record<string,string> = {
  INBOX:"站内已记录", PENDING:"等待投递", DELIVERED:"外部已送达", PARTIAL:"部分送达", EXPIRED:"已过期",
  FAILED:"投递失败", SUPPRESSED:"已拦截",
};
const subscriptions = "/api/push/subscriptions";
const history = "/api/alerts/history";
type Scope = PushSubItem["strategy"];
const scopeLabel = {long:"长期投资",short:"短线交易",both:"全部策略",shared:"公共消息"};
const defaults = Object.fromEntries(choices.map(([key]) => [key,key !== "RESEARCH" && key !== "FUND_RISK" && key !== "FEED"]));
const failure = (err: unknown) => err instanceof Error && err.message ? err.message : "请求未完成，请检查连接";
const sync = () => Promise.all([refresh(subscriptions, true), refresh(history, true)]);

function keywords(input: string) {
  return [...new Set(input.split(/[,，、;；\n]+/).map(word => word.trim()).filter(Boolean))];
}

function KeywordMatches({ terms, important }: { terms: string[]; important: boolean }) {
  // Match the same public title and excerpt that would be sent. Keep all typing local.
  const { data, error } = useResource<News>("/api/news");
  if (error || !data) return <p className="footnote">{error || "正在读取最近的快讯…"}</p>;
  const query = terms.map(word => word.normalize("NFKC").toLowerCase());
  const available = data.items.filter(x => x.priority === 2);
  const hits = available.filter(x => {
    const text = (Array.from(x.title).slice(0,240).join("") + "\n" +
      Array.from(x.summary || x.title).slice(0,460).join("")).normalize("NFKC").toLowerCase();
    return query.some(word => text.includes(word));
  });
  const matched = important ? hits.filter(x => x.important) : hits;
  return <div className="keyword-match" aria-live="polite">
    <p>最近 {available.length} 条快讯中，{matched.length} 条符合筛选</p>
    {matched.slice(0,2).map(x => <p key={x.id} title={x.title}>{x.title}</p>)}
    {hits.length > matched.length && <p className="footnote">另有 {hits.length - matched.length} 条普通快讯命中关键词，
      已被“只接收重要消息和风险公告”排除。</p>}
    <p className="footnote">仅预览匹配结果，不计免打扰和时效。历史快讯不会补发。</p>
  </div>;
}

function Preferences({ sub, session }: { sub?: PushSubItem; session: Session }) {
  const scopes: Scope[] = session.strategies.length === 2 ? ["both","long","short"] : session.strategies;
  const [scope, select] = useState<Scope>(sub && scopes.includes(sub.strategy) ? sub.strategy : scopes[0]);
  const [levels, choose] = useState(sub?.sub_levels || defaults);
  const [active, enable] = useState(sub?.is_active ?? true);
  const [important, limit] = useState(sub?.important_only ?? true);
  const [input, setInput] = useState(sub?.news_keywords?.join("，") || "");
  const [suggestion, suggest] = useView("news-alert-keyword", "");
  const keywordId = useId();
  const terms = keywords(input);
  const invalid = terms.length > 12 || terms.some(word => Array.from(word).length > 32);
  const [dnd, mute] = useState(sub?.dnd_enabled ?? false);
  const [busy, pending] = useState(false);
  const [removing, remove] = useState(false);
  const [error, fail] = useState("");
  const [status, note] = useState("");
  const inbox = !sub || sub.channel_type === "INBOX";
  const applicable = choices.filter(([code]) => code !== "NEWS" && (code === "FEED" ||
    (code === "ETF" || code === "RESEARCH" || code === "FUND_RISK" ? scope !== "short" : scope !== "long")));
  const selected = applicable.filter(([code]) => levels[code]).length;
  const included = terms.includes(suggestion);
  function edited() {
    fail("");
    note("保存后生效");
  }
  function addKeyword() {
    if (!levels.NEWS) choose({...levels, NEWS: true});
    if (!included) setInput([...terms, suggestion].join("，"));
    suggest("");
    edited();
  }
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    const prefs = {strategy: scope, news_keywords: invalid ? sub?.news_keywords ?? [] : terms,
      sub_levels: levels, is_active: active, important_only: important, dnd_enabled:dnd,
      dnd_start: String(fields.get("start") || "15:05"), dnd_end: String(fields.get("end") || "09:15")};
    fail("");
    note("");
    if (invalid && levels.NEWS) { fail("最多可设 12 个关键词，每个词不超过 32 字"); return; }
    if (dnd && prefs.dnd_start === prefs.dnd_end) { fail("免打扰的起止时间不能相同"); return; }
    pending(true);
    try {
      if (sub) await api.updatePushSubscription(sub.id, prefs);
      else await api.createPushSubscription({channel_type:"INBOX", endpoint:"", device_label:"站内收件箱", ...prefs});
      if (invalid) setInput(prefs.news_keywords.join("，"));
      note("偏好已保存");
      await refresh(subscriptions, true);
    } catch (err) { fail(failure(err)); }
    finally { pending(false); }
  }
  async function unlink() {
    if (!sub) return;
    pending(true);
    try { await api.deletePushSubscription(sub.id); await sync(); }
    catch (err) { fail(failure(err)); }
    finally { pending(false); }
  }
  return <form onSubmit={save} className="panel preferences" onChange={edited}>
    <div className="row-between wrap">
      <h2>{inbox ? "站内提醒" : sub.device_label}</h2>
      {sub && <label className="check"><input type="checkbox" checked={active} onChange={e => enable(e.target.checked)} />启用</label>}
    </div>
    {session.browser_workspace ? <p className="footnote">提醒仅关联此浏览器。换设备或清除 Cookie 后将从空白记录开始。</p> :
      !sub && <p className="footnote">保存后可随时更改或暂停提醒。</p>}
    {!inbox && <p className="footnote">{channels[sub.channel_type] || "浏览器通知"} · {sub.endpoint}</p>}
    <div className="keyword-options" id={inbox ? "keywords" : undefined}>
      <div className="tools">
        <label className="check"><input type="checkbox" checked={!!levels.NEWS}
          onChange={e => choose({...levels, NEWS: e.target.checked})} />消息与公告</label>
        {levels.NEWS && <label className="check"><input type="checkbox" checked={important}
          onChange={e => limit(e.target.checked)} />只接收重要消息和风险公告</label>}
      </div>
      {inbox && suggestion && <div className="tools keyword-suggestion">
        <span>搜索词「{suggestion}」{included && levels.NEWS && "已在列表中"}</span>
        {(!included || !levels.NEWS) && <button className="text-btn" type="button" onClick={addKeyword}>
          <Plus />{levels.NEWS ? "加入关键词" : "勾选消息并加入关键词"}
        </button>}
        <button className="icon-btn" type="button" aria-label="忽略搜索词" onClick={() => suggest("")}><X /></button>
      </div>}
      {levels.NEWS && <>
        <div className="row-between">
          <label htmlFor={keywordId}>快讯关键词</label>
          {input && <button className="text-btn" type="button" onClick={() => { setInput(""); edited(); }}>
            <X />清空关键词
          </button>}
        </div>
        <input type="text" id={keywordId} aria-label="快讯关键词" autoComplete="off" maxLength={780} value={input}
          onChange={e => setInput(e.target.value)} placeholder="多个词用逗号分隔，留空不限" aria-invalid={invalid}
          aria-describedby={keywordId + "-help"} />
        <p className="footnote" id={keywordId + "-help"}>只筛选快讯标题和摘要，包含任一词即可。最多 12 个词，每词限 32 字。</p>
        {invalid ? <p className="warning" role="alert">关键词过多或过长，请缩短后再保存。</p> :
          terms.length > 0 && <KeywordMatches terms={terms} important={important} />}
      </>}
    </div>
    <details className="alert-more">
      <summary>{session.strategies.includes("long") ? "ETF 与策略提醒" : "策略与其他提醒"}
        <span className="footnote">{scopeLabel[scope]} · 已选 {selected} 项</span><ChevronDown /></summary>
      <div className="alert-options">
        <label className="tools">策略范围
          <select value={scope} onChange={e => select(e.target.value as Scope)}>
            {scopes.map(s => <option value={s} key={s}>{scopeLabel[s]}</option>)}
          </select>
        </label>
        <p className="footnote">公共快讯适用于全部策略。个股公告仅匹配短线预案或持仓。</p>
        <div className="choice-grid">
          {applicable.map(([code, label]) => <label className="check" key={code}>
            <input type="checkbox" checked={!!levels[code]} onChange={e => choose({...levels,[code]:e.target.checked})} />{label}
          </label>)}
        </div>
        {scope !== "short" && levels.RESEARCH && <p className="footnote">
          推送盘前模拟目标、双源开盘核验和当天收盘简报。跨市场模拟因缺少开盘证据而跳过调仓时也会提醒。免打扰期间不发送。
          <Link className="fund-link" href="/research#forward"> 查看登记后跟踪</Link>
        </p>}
        {scope !== "short" && levels.FUND_RISK && <p className="footnote">
          跟踪六只年化研究标的及四只标普 500 ETF 的停复牌、折溢价、清算与份额变动公告。开盘前也会提示上一交易日的公告。
          按公告日汇总，生效日期以原文为准。<Link className="fund-link" href="/etf?code=513500.SH#disclosure">查看基金公告</Link>
        </p>}
        {levels.FEED && <p className="footnote">
          快讯源连续采集失败或长时间未检查时提醒，恢复后再提示一次。默认间隔为 5 分钟，没有新稿不会触发。遵守免打扰设置。
          <Link className="fund-link" href="/news#sources"> 查看采集状态</Link>
        </p>}
      </div>
    </details>
    <label className="check"><input type="checkbox" checked={dnd} onChange={e => mute(e.target.checked)} />免打扰（北京时间）</label>
    <div className="tools" hidden={!dnd}>
      <input type="time" name="start" aria-label="开始免打扰" required={dnd} defaultValue={sub?.dnd_start || "15:05"}/>至
      <input type="time" name="end" aria-label="结束免打扰" required={dnd} defaultValue={sub?.dnd_end || "09:15"}/>
      {scope !== "long" && levels.P0 && <p className="footnote">P0 熔断提醒不受免打扰时段限制。</p>}
    </div>
    <div className="tools">
      <button className="button primary" type="submit" disabled={busy}><Check />{busy ? "处理中…" : "保存提醒设置"}</button>
      {status && <span role="status" className="muted">{status}</span>}
      {!inbox && !removing && <button type="button" className="text-btn" onClick={() => remove(true)}><Trash2 />解除绑定</button>}
      {removing && <>
        <button type="button" className="text-btn" onClick={unlink} disabled={busy}>确认解除</button>
        <button type="button" className="text-btn" onClick={() => remove(false)}>取消</button>
      </>}
    </div>
    {error && <div role="alert" className="warning">{error}</div>}
  </form>;
}

function Destinations({ enabled }: {enabled: boolean}) {
  const [busy, pending] = useState(false);
  const [status, note] = useState("");
  async function create(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    const form = event?.currentTarget;
    pending(true);
    note("");
    try {
      if (form) {
        const fields = new FormData(form);
        await api.createPushSubscription({channel_type:String(fields.get("kind")), endpoint:String(fields.get("url")).trim(),
          device_label:String(fields.get("label")).trim() || String(fields.get("kind"))});
        form.reset();
      } else {
        if (detectIosNonStandalone()) throw new Error("请先将页面添加到 iOS 主屏幕，再打开订阅。");
        await subscribeBrowserWebPush();
      }
      await refresh(subscriptions,true);
      note("已绑定，请核对该通道的订阅设置。");
    } catch(err) { note(failure(err)); }
    finally { pending(false); }
  }
  return <details className="panel alert-more">
    <summary>外部推送<span className="footnote">{enabled ? "已开放" : "未启用"}</span><ChevronDown /></summary>
    {enabled ? <div className="alert-options">
      <button className="button" disabled={busy} onClick={() => create()}><Smartphone />订阅浏览器通知</button>
      <form className="destination" onSubmit={create}>
        <select name="kind" aria-label="通道类型">{Object.entries(channels).map(([k,v]) => <option value={k} key={k}>{v}</option>)}</select>
        <input name="label" placeholder="通道备注" aria-label="通道备注" maxLength={48} />
        <input name="url" required type="password" autoComplete="off" aria-label="推送地址" placeholder="受信任的 HTTPS 地址" maxLength={1024}/>
        <button className="button" disabled={busy}>绑定通道</button>
      </form>
      {status && <p role="status">{status}</p>}
    </div> : <p className="footnote">当前仅使用站内提醒。浏览器通知和企业微信、钉钉、飞书等渠道需在服务端单独开启。</p>}
  </details>;
}

type InboxPage = {items: AlertHistoryItem[]; before: number | null};
const modes = [["all","全部"], ["unread","未读"]] as const;

type ReceiptScope = AlertHistoryItem["strategy"] | "all";
const pageSize = 8;

function Verification() {
  const [busy, pending] = useState(false);
  const [status, note] = useState("");
  async function check() {
    pending(true);
    note("");
    try {
      const result = await api.sendTestPush();
      note(result.status === "DUPLICATE" ? "最新快讯已核验过，未重复投递" :
        result.status === "INBOX" ? "最新快讯已送达站内收件箱" : "本次未送达");
      await Promise.all([refresh(history, true), refresh("/api/alerts/unread", true)]);
    } catch(err) { note(failure(err)); }
    finally { pending(false); }
  }
  return <details className="alert-more">
    <summary>检查提醒能否送达<ChevronDown /></summary>
    <div className="alert-options">
      <p className="footnote">用最新真实快讯核验，只发到自己的站内收件箱。同一条快讯只核验一次。</p>
      <div className="tools">
        <button type="button" className="button" onClick={check} disabled={busy}><Send />核验站内提醒</button>
        {status && <span role="status" className="muted">{status}</span>}
      </div>
    </div>
  </details>;
}

function Receipts({ first, count, error, session }: {
  first?: InboxPage; count?: number; error?: string; session?: Session;
}) {
  const [busy, pending] = useState(false);
  const [status, note] = useState("");
  const [mode, filter] = useView<"all"|"unread">("inbox-mode", "all");
  const [scope, choose] = useView<ReceiptScope>("inbox-scope", "all");
  const [cursors, page] = useState<number[]>([]);
  const before = cursors.at(-1);
  // Use the first 50 rows immediately. If older matching records may be missing, query by
  // scope and ID cursor so a stream of new arrivals never changes the next page boundary.
  const matches = first?.items.filter(r => (!before || r.id < before) &&
    (scope === "all" || r.strategy === scope) && (mode === "all" || r.unread));
  const local = !first || !first.before || (matches?.length ?? 0) > pageSize ||
    (mode === "unread" && count !== undefined && first.items.filter(r => r.unread).length === count);
  const params = new URLSearchParams();
  if (scope !== "all") params.set("strategy", scope);
  if (before) params.set("before", String(before));
  if (mode === "unread") params.set("unread", "true");
  const other = useResource<InboxPage>(local ? "" : history + "?" + params, 30000);
  const rows = local ? matches : other.data?.items;
  const items = rows?.slice(0, pageSize);
  const next = rows && rows.length > pageSize ? rows[pageSize - 1].id : null;
  const ids = items?.filter(r => r.unread).map(r => r.id) || [];

  function move(to: number[]) {
    page(to);
    note("");
    document.getElementById("receipts")?.scrollIntoView({block: "start"});
  }
  async function mark(selected: number[]) {
    pending(true);
    note("");
    try { await readAlerts(selected); }
    catch (err) { note(failure(err)); }
    finally { pending(false); }
  }
  return <section id="receipts" className="panel list-panel receipts" aria-label="提醒记录">
    <div className="row-between wrap"><h2>提醒记录</h2>
      {count !== undefined && <span role="status" className={count > 0 ? "inbox-count" : "muted"}>共 {count} 条未读</span>}
    </div>
    <div className="row-between wrap inbox-tools">
      <Segments label="提醒筛选" items={modes} value={mode} set={m => { filter(m); page([]); note(""); }} />
      <select aria-label="按策略筛选提醒" value={scope} onChange={e => {
        choose(e.target.value as ReceiptScope); page([]); note("");
      }}>
        <option value="all">全部策略</option>
        {session?.strategies.map(item => <option key={item} value={item}>{scopeLabel[item]}</option>)}
        <option value="shared">{scopeLabel.shared}</option>
      </select>
    </div>
    {(mode !== "all" || scope !== "all" || ids.length > 0) && <div className="tools inbox-tools">
      {(mode !== "all" || scope !== "all") && <button className="text-btn" type="button"
        onClick={() => { choose("all"); filter("all"); page([]); note(""); }}><X />清除筛选</button>}
      {ids.length > 0 && <button className="text-btn" disabled={busy} onClick={() => void mark(ids)}>本页标为已读</button>}
    </div>}
    {(status || other.error || error) && <p role="alert" className="warning">{status || other.error || error}</p>}
    {items?.length ? <ol>{items.map(r => <li key={r.id} data-unread={r.unread}>
      <div className="row-between wrap"><span className="story-meta"><span className="tag neutral">{scopeLabel[r.strategy]}</span>
        {choices.find(([code]) => code === r.level)?.[1] || r.level} · {fmtAlertTime(r.created_at)}</span>
        <span className="muted">{delivery[r.delivery_status] || r.delivery_status}</span>
      </div>
      <Link href={r.target_url || "/news"} onClick={() => { if (r.unread) void mark([r.id]); }}>
        {r.unread && <span className="sr-only">未读</span>}{r.title}<ChevronRight />
      </Link>
      {r.body && <p>{r.body}</p>}
      <div className="row-between wrap"><p className="footnote">{r.source_footer} {r.error_detail}</p>
        {r.unread && <button className="text-btn" disabled={busy} onClick={() => void mark([r.id])}>标为已读</button>}
      </div>
    </li>)}</ol> : items ? <div role="status" className="empty">
      {mode === "unread" ? "本页没有未读提醒" : scope !== "all" ? "当前策略暂无提醒记录" : "暂无提醒记录"}
      {mode === "all" && scope === "all" && <Link className="text-btn" href="/news">查看消息中心<ChevronRight /></Link>}
    </div> : !error && !other.error && <Message text="读取提醒记录…" />}
    {(next || before) && <div className="tools wrap">
      {before && <button className="button" onClick={() => move(cursors.slice(0,-1))}>上一页</button>}
      <span className="muted">第 {cursors.length + 1} 页</span>
      {next && <button className="button" onClick={() => move([...cursors,next])}>更早记录</button>}
    </div>}
    <Verification />
  </section>;
}

export default function AlertsPage() {
  const { data: session } = useSession();
  const { wsConnected } = useMarket();
  const subs = useResource<{items:PushSubItem[]}>(subscriptions,60000);
  const inbox = useResource<InboxPage>(history,30000);
  const unread = useResource<{count:number}>("/api/alerts/unread");
  const local = subs.data?.items.find(s => s.channel_type === "INBOX");
  const external = subs.data?.items.filter(s => s.channel_type !== "INBOX");
  const ready = !!(subs.data || subs.error);
  useEffect(() => {
    if (!ready || (location.hash !== "#receipts" && location.hash !== "#keywords")) return;
    const id = requestAnimationFrame(() => document.getElementById(location.hash.slice(1))?.scrollIntoView({block: "start"}));
    return () => cancelAnimationFrame(id);
  }, [ready]);
  return <div className="stack alerts">
    <Heading title="提醒订阅" subtitle={wsConnected ? undefined : "消息通道重连中"}>
      <div className="alert-actions">
        <a className="button" href="#receipts" aria-label="提醒记录">提醒记录
          {!!unread.data?.count && <span className="unread-count">{unread.data.count > 99 ? "99+" : unread.data.count}</span>}
        </a>
        <Refresh run={() => Promise.all([sync(), unread.refresh()])} busy={subs.busy || inbox.busy} />
      </div>
    </Heading>
    {(subs.error || unread.error) && <p className="warning" role="alert">{subs.error || unread.error}</p>}
    <div className="split-panels alert-columns">
      <div className="stack">
        {session && subs.data ? <Preferences session={session} sub={local} /> :
          <Message text={subs.error || "读取提醒设置…"} />}
        {session && external?.map(s => <Preferences key={s.id} session={session} sub={s} />)}
        {session?.strategies.includes("long") && <Link className="text-btn" href="/etf"><Bell />在 ETF 自选中设置异动阈值<ChevronRight /></Link>}
        {session && !session.browser_workspace && <Destinations enabled={session.external_push} />}
      </div>
      <Receipts session={session} first={inbox.data} count={unread.data?.count} error={inbox.error} />
    </div>
  </div>;
}
