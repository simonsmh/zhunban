"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { Bell, Check, ChevronRight, Send, Smartphone, Trash2 } from "lucide-react";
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
  const matched = available.filter(x => {
    if (important && !x.important) return false;
    const text = (Array.from(x.title).slice(0,240).join("") + "\n" +
      Array.from(x.summary || x.title).slice(0,460).join("")).normalize("NFKC").toLowerCase();
    return query.some(word => text.includes(word));
  });
  return <div className="keyword-match" aria-live="polite">
    <p>最近 {available.length} 条快讯中，{matched.length} 条符合筛选</p>
    {matched.slice(0,2).map(x => <p key={x.id}>{x.title}</p>)}
  </div>;
}

function Preferences({ sub, session }: { sub?: PushSubItem; session: Session }) {
  const scopes: Scope[] = session.strategies.length === 2 ? ["both","long","short"] : session.strategies;
  const [scope, select] = useState<Scope>(sub && scopes.includes(sub.strategy) ? sub.strategy : scopes[0]);
  const [levels, choose] = useState(sub?.sub_levels || defaults);
  const [active, enable] = useState(sub?.is_active ?? true);
  const [important, limit] = useState(sub?.important_only ?? true);
  const [input, setInput] = useState(sub?.news_keywords?.join("，") || "");
  const terms = keywords(input);
  const invalid = terms.length > 12 || terms.some(word => Array.from(word).length > 32);
  const [dnd, mute] = useState(sub?.dnd_enabled ?? false);
  const [busy, pending] = useState(false);
  const [removing, remove] = useState(false);
  const [error, fail] = useState("");
  const [status, note] = useState("");
  const inbox = !sub || sub.channel_type === "INBOX";
  const applicable = choices.filter(([code]) => code === "NEWS" || code === "FEED" || (code === "ETF" || code === "RESEARCH" || code === "FUND_RISK" ? scope !== "short" : scope !== "long"));
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    const prefs = {strategy: scope, news_keywords: terms, sub_levels: levels, is_active: active, important_only: important, dnd_enabled:dnd,
      dnd_start: String(fields.get("start") || "15:05"), dnd_end: String(fields.get("end") || "09:15")};
    fail("");
    note("");
    if (invalid) { fail("最多可设 12 个关键词，每个词不超过 32 字"); return; }
    if (dnd && prefs.dnd_start === prefs.dnd_end) { fail("免打扰的起止时间不能相同"); return; }
    pending(true);
    try {
      if (sub) await api.updatePushSubscription(sub.id, prefs);
      else await api.createPushSubscription({channel_type:"INBOX", endpoint:"", device_label:"站内收件箱", ...prefs});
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
  return <form onSubmit={save} className="panel preferences" onChange={() => note("")}>
    <div className="row-between wrap">
      <h2>{inbox ? "站内提醒" : sub.device_label}</h2>
      {sub && <label className="check"><input type="checkbox" checked={active} onChange={e => enable(e.target.checked)} />启用</label>}
    </div>
    {session.browser_workspace ? <p className="footnote">提醒和自选仅关联此浏览器。清除 Cookie 或换设备后会从空白记录开始。</p> :
      !sub && <p className="footnote">默认接收策略信号与重要消息。保存后可随时更改或暂停。</p>}
    {!inbox && <p className="footnote">{channels[sub.channel_type] || "浏览器通知"} · {sub.endpoint}</p>}
    <label className="tools">策略范围
      <select value={scope} onChange={e => select(e.target.value as Scope)}>{scopes.map(s => <option value={s} key={s}>{scopeLabel[s]}</option>)}</select>
    </label>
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
      关注六只年化研究标的及四只标普500 ETF的停复牌、折溢价、清算与份额变动公告。开盘前也会提示上一交易日的公告。
      按公告日汇总，生效日期以原文为准。<Link className="fund-link" href="/etf?code=513500.SH#disclosure">查看基金公告</Link>
    </p>}
    {levels.FEED && <p className="footnote">
      快讯源连续采集失败或长时间未检查时提醒，恢复后再提示一次。默认间隔为 5 分钟，没有新稿不会触发。遵守免打扰设置。
      <Link className="fund-link" href="/news"> 查看采集状态</Link>
    </p>}
    {levels.NEWS && <div className="keyword-options">
      <label className="check"><input type="checkbox" checked={important} onChange={e => limit(e.target.checked)} />只接收重要消息和风险公告</label>
      <label>快讯关键词
        <input type="text" aria-label="快讯关键词" autoComplete="off" maxLength={780} value={input}
          onChange={e => setInput(e.target.value)} placeholder="选填，多个词用逗号分隔" aria-invalid={invalid} />
      </label>
      <p className="footnote">填写后，快讯标题或推送摘要还需命中任一词。公告和策略信号不受关键词限制。最多 12 个词，每词限 32 字。</p>
      {invalid ? <p className="warning">关键词过多或过长，请缩短后再保存。</p> :
        terms.length > 0 && <KeywordMatches terms={terms} important={important} />}
    </div>}
    <hr />
    <label className="check"><input type="checkbox" checked={dnd} onChange={e => mute(e.target.checked)} />免打扰（北京时间）</label>
    <div className="tools" hidden={!dnd}>
      <input type="time" name="start" aria-label="开始免打扰" required defaultValue={sub?.dnd_start || "15:05"}/>至
      <input type="time" name="end" aria-label="结束免打扰" required defaultValue={sub?.dnd_end || "09:15"}/>
    </div>
    <p className="footnote">公共快讯适用于全部策略。个股公告仅匹配短线预案或持仓。P0 熔断提醒不受免打扰时段限制。</p>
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
  return <section className="panel list-panel">
    <div className="row-between wrap"><h2>外部推送</h2><span className="tag neutral">{enabled ? "已开放" : "未启用"}</span></div>
    {enabled ? <>
      <button className="button" disabled={busy} onClick={() => create()}><Smartphone />订阅浏览器通知</button>
      <form className="destination" onSubmit={create}>
        <select name="kind" aria-label="通道类型">{Object.entries(channels).map(([k,v]) => <option value={k} key={k}>{v}</option>)}</select>
        <input name="label" placeholder="通道备注" aria-label="通道备注" maxLength={48} />
        <input name="url" required type="password" autoComplete="off" aria-label="推送地址" placeholder="受信任的 HTTPS 地址" maxLength={1024}/>
        <button className="button" disabled={busy}>绑定通道</button>
      </form>
      {status && <p role="status">{status}</p>}
    </> : <p className="muted">当前仅使用站内提醒。浏览器通知和企业微信、钉钉、飞书等渠道需在服务端单独开启。</p>}
  </section>;
}

type InboxPage = {items: AlertHistoryItem[]; before: number | null};
const modes = [["all","全部"], ["unread","未读"]] as const;

type ReceiptScope = AlertHistoryItem["strategy"] | "all";
const pageSize = 8;

function Receipts({ first, count, ready, session }: {
  first?: InboxPage; count?: number; ready: boolean; session?: Session;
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
  const loaded = !!first && ready;

  useEffect(() => {
    if (!loaded || location.hash !== "#receipts") return;
    const id = requestAnimationFrame(() => document.getElementById("receipts")?.scrollIntoView({block: "start"}));
    return () => cancelAnimationFrame(id);
  }, [loaded]);

  function move(to: number[]) {
    page(to);
    note("");
    document.getElementById("receipts")?.scrollIntoView({block: "start"});
  }
  async function check() {
    pending(true);
    note("");
    try {
      const result = await api.sendTestPush();
      note(result.status === "DUPLICATE" ? "最新快讯已核验过，未重复投递" :
        result.status === "INBOX" ? "已将最新快讯送入本人的站内收件箱" : "本次未送达");
      await refresh(history,true);
    } catch(err) { note(failure(err)); }
    finally { pending(false); }
  }
  async function mark(selected: number[]) {
    pending(true);
    note("");
    try { await readAlerts(selected); }
    catch (err) { note(failure(err)); }
    finally { pending(false); }
  }
  return <section id="receipts" className="panel list-panel receipts">
    <div className="row-between wrap"><h2>提醒记录</h2>
      <button type="button" className="button" onClick={check} disabled={busy}><Send />核验站内提醒</button></div>
    <p className="footnote">核验只使用最新真实快讯，仅发给本人，不发往外部渠道。同一条快讯只核验一次。</p>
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
    <div className="row-between wrap inbox-tools">
      {count !== undefined && <span className="muted">共 {count} 条未读</span>}
      {ids.length > 0 && <button className="text-btn" disabled={busy} onClick={() => void mark(ids)}>本页标为已读</button>}
    </div>
    {(status || other.error) && <p role="status" className="muted">{status || other.error}</p>}
    {items?.length ? <ol>{items.map(r => <li key={r.id} data-unread={r.unread}>
      <div className="row-between wrap"><span className="story-meta"><span className="tag neutral">{scopeLabel[r.strategy]}</span>
        {r.level === "RESEARCH" ? "年化跟踪" : r.level === "FUND_RISK" ? "研究基金公告" : r.level === "FEED" ? "快讯采集状态" : r.level} · {fmtAlertTime(r.created_at)}</span>
        <span className="muted">{delivery[r.delivery_status] || r.delivery_status}</span>
      </div>
      <Link href={r.target_url || "/news"} onClick={() => { if (r.unread) void mark([r.id]); }}>{r.title}<ChevronRight /></Link>
      {r.body && <p>{r.body}</p>}
      <div className="row-between wrap"><p className="footnote">{r.source_footer} {r.error_detail}</p>
        {r.unread && <button className="text-btn" disabled={busy} onClick={() => void mark([r.id])}>标为已读</button>}
      </div>
    </li>)}</ol> : <Message text={items ? mode === "unread" ? "本页没有未读提醒" : "暂无提醒记录" : "读取本人收件箱…"} />}
    {(next || before) && <div className="tools wrap">
      {before && <button className="button" onClick={() => move(cursors.slice(0,-1))}>上一页</button>}
      <span className="muted">第 {cursors.length + 1} 页</span>
      {next && <button className="button" onClick={() => move([...cursors,next])}>更早记录</button>}
    </div>}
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
  return <div className="stack alerts">
    <Heading title="提醒订阅" subtitle={wsConnected ? "消息通道已连接" : "消息通道重连中"}>
      <div className="tools">
        <a className="text-btn" href="#receipts">提醒记录<ChevronRight /></a>
        <Refresh run={() => Promise.all([sync(), unread.refresh()])} busy={subs.busy || inbox.busy} />
      </div>
    </Heading>
    {(subs.error || inbox.error) && <p className="warning" role="alert">{subs.error || inbox.error}</p>}
    <div className="split-panels alert-columns">
      <div className="stack">
        {session && subs.data ? <Preferences session={session} sub={local} /> :
          <Message text={subs.error || "读取提醒设置…"} />}
        {session && external?.map(s => <Preferences key={s.id} session={session} sub={s} />)}
        {session?.strategies.includes("long") && <Link className="text-btn" href="/etf"><Bell />在 ETF 自选中设置异动阈值<ChevronRight /></Link>}
        {session && !session.browser_workspace && <Destinations enabled={session.external_push} />}
      </div>
      <Receipts session={session} first={inbox.data} count={unread.data?.count} ready={!!subs.data} />
    </div>
  </div>;
}
