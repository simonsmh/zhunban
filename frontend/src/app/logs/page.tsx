"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, ChevronDown, LockKeyhole, ShieldCheck, TriangleAlert } from "lucide-react";
import { Heading, Refresh } from "@/components/Investing";
import { counters, diagnosis, readLog, week, type Counts, type LogSummary } from "@/lib/auctionLog";
import "./logs.css";

const groups: [string, (keyof Counts)[]][] = [
  ["调度 · 次", ["dispatches", "no_scope", "no_pending", "calendar_skip", "scan_error"]],
  ["请求 · 条", ["queued", "cached", "joined", "backoff"]],
  ["批次 · 次", ["batches", "finished", "skipped", "cancelled", "error"]],
  ["结果 · 条", ["attempted", "new_quotes", "reused_book", "ready", "needs_book", "empty", "failed"]],
];
const errors = {
  locked: "未获授权。服务端未启用只读密钥，或密钥不匹配。",
  invalid: "请使用专用的运维只读密钥，不是账户登录令牌。",
  insecure: "请通过 HTTPS 安全连接查看明细。",
  unavailable: "取价明细暂时无法读取，请稍后重试。",
};

function Stats({ counts: c }: { counts: Counts }) {
  const warnings = c.scan_error + c.error + c.failed;
  return <>
    <p role="status">{diagnosis(c)}</p>
    <dl className="audit-metrics">
      {(["fresh_quotes", "fresh_ready", "needs_book", "failed"] as const).map(k =>
        <div key={k}><dt>{counters[k]}</dt><dd>{c[k]}<small> 条</small></dd></div>)}
    </dl>
    {warnings > 0 && <p className="audit-problem"><TriangleAlert aria-hidden />
      扫描失败 {c.scan_error} 次，批次异常 {c.error} 次，取价失败 {c.failed} 条。</p>}
    <details className="audit-breakdown">
      <summary>查看调度、请求和证据计数<ChevronDown aria-hidden /></summary>
      {groups.map(([title, keys]) => <div className="audit-group" key={title}>
        <h3>{title}</h3>
        <dl>{keys.map(k => <div key={k}><dt>{counters[k]}</dt><dd>{c[k]}</dd></div>)}</dl>
      </div>)}
    </details>
    <p className="audit-note">定时新取价只算窗口内开始并正常完成的批次，已扣除复用盘口。
      计数可重复，不代表任一预案已核对。</p>
  </>;
}

function Coverage({ log, date, select }: { log: LogSummary; date: string; select: (d: string) => void }) {
  const observed = log.days.find(d => d.date === date)?.observed;
  return <section className="panel audit-panel" aria-labelledby="log-title">
    <div className="row-between wrap">
      <h2 id="log-title"><Activity aria-hidden />09:25 竞价调度</h2>
      <time dateTime={date}>{date}{date === log.today && " · 今天"}</time>
    </div>
    <div className="audit-summary" aria-live="polite">
      {observed ? <>
        <strong>{observed}<span> / 15 个时段有记录</span></strong>
        <progress aria-label="调度时段覆盖" max={15} value={observed} />
      </> : <strong>暂无调度记录</strong>}
      <p>{observed ? "记录只说明定时任务运行过，不代表已取到竞价价格。" :
        "仅凭缺少记录，无法判断取价是否成功。日志启用前的数据不会补录。"}</p>
    </div>
    <div className="audit-week" role="group" aria-label="选择日期查看调度覆盖">
      {week(log.today).map(d => {
        const n = log.days.find(row => row.date === d)?.observed;
        return <button type="button" key={d} onClick={() => select(d)} aria-pressed={date === d}
          aria-label={d + (n ? `，已覆盖 ${n} 个时段` : "，暂无调度记录")}>
          <span>{d === log.today ? "今天" : d.slice(5).replace("-", "/")}</span>
          <b>{n ? n + "/15" : "—"}</b>
        </button>;
      })}
    </div>
    <p className="audit-note">工作日 09:25 至 09:29，每 20 秒检查一次。横线表示该日暂无记录。</p>
  </section>;
}

export default function LogsPage() {
  const [summary, setSummary] = useState<LogSummary>();
  const [details, setDetails] = useState<LogSummary>();
  const [selected, select] = useState("");
  const [busy, setBusy] = useState<"public" | "operator" | null>("public");
  const [prompt, setPrompt] = useState(false);
  const [warning, setWarning] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController | null>(null);
  const log = details ?? summary;
  const date = log && week(log.today).includes(selected) ? selected : log?.today;
  const counts = details?.days.find(d => d.date === date)?.counts;

  const lock = useCallback(() => {
    if (input.current) input.current.value = "";
    setDetails(undefined);
    setPrompt(false);
    setWarning("");
    setBusy(value => value === "operator" ? null : value);
  }, []);

  const load = useCallback(async (operator: boolean) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const key = operator ? input.current?.value.trim() ?? "" : undefined;
    if (input.current) input.current.value = "";
    const timeout = window.setTimeout(() => controller.abort(), 12000);
    const result = await readLog(controller.signal, key);
    window.clearTimeout(timeout);
    if (request.current !== controller) return;
    request.current = null;
    setBusy(null);
    if (!operator) {
      setSummary(typeof result === "string" ? undefined : result);
    } else if (typeof result === "string") setWarning(errors[result]);
    else {
      setDetails(result);
      setPrompt(false);
    }
  }, []);

  function unlock() {
    setBusy("operator");
    setWarning("");
    return load(true);
  }
  function refresh() {
    lock();
    setBusy("public");
    return load(false);
  }

  useEffect(() => {
    // Do not publish responses after navigating away, including a Back/Forward cache restore.
    const stop = () => {
      request.current?.abort();
      request.current = null;
    };
    void load(false);
    const hide = () => { stop(); lock(); };
    window.addEventListener("pagehide", hide);
    return () => { hide(); window.removeEventListener("pagehide", hide); };
  }, [load, lock]);

  useEffect(() => {
    if (prompt) input.current?.focus();
    if (!details && !prompt) return;
    const clear = () => {
      request.current?.abort();
      request.current = null;
      lock();
    };
    const hidden = () => { if (document.hidden) clear(); };
    document.addEventListener("visibilitychange", hidden);
    const timer = window.setTimeout(clear, 5 * 60_000);
    return () => {
      document.removeEventListener("visibilitychange", hidden);
      window.clearTimeout(timer);
    };
  }, [details, prompt, lock]);

  return <div className="stack audit-logs">
    <Heading title="日志" subtitle="近 7 天 · 北京时间">
      <Refresh run={refresh} busy={busy !== null} />
    </Heading>
    {busy === "public" ? <section className="panel muted" role="status">正在读取竞价日志…</section> :
      log && date ? <Coverage log={log} date={date} select={select} /> :
      <section className="panel audit-panel" role="alert">
        <h2><TriangleAlert aria-hidden />竞价日志暂时无法读取</h2><p>请稍后刷新。当前无法判断调度是否运行。</p>
      </section>}
    <section className="panel audit-panel" aria-labelledby="ops-title">
      <div className="row-between wrap">
        <h2 id="ops-title">{details ? <ShieldCheck aria-hidden /> : <LockKeyhole aria-hidden />}取价明细</h2>
        {details ? <button type="button" className="button" onClick={lock}>锁定明细</button>
          : <span className="audit-note">已锁定</span>}
      </div>
      {details ? <>
        <p className="audit-note">{date} · 仅定时任务，不含页面、手动或补漏请求。刷新或离开页面后锁定。</p>
        {counts ? <Stats counts={counts} /> : <p role="status">这一天还没有取价汇总。</p>}
      </> : <>
        <p>查看定时任务是否取得新价格、证据是否完整，以及失败原因的分类计数。</p>
        <p className="audit-note">仅限运维。需先在服务端配置独立只读密钥，普通账户不自动获得权限。</p>
        {!prompt ? <button type="button" className="button" onClick={() => setPrompt(true)}
          disabled={busy !== null}>使用只读密钥查看</button> :
          <div className="audit-auth">
            <label htmlFor="audit-read-key">运维只读密钥</label>
            <div className="audit-entry">
              <input id="audit-read-key" ref={input} type="password" autoComplete="off" autoCapitalize="none"
                spellCheck={false} data-lpignore="true" data-1p-ignore="true" aria-describedby="key-note"
                disabled={busy !== null} onKeyDown={e => {
                  if (e.key === "Enter" && !e.nativeEvent.isComposing && !busy) void unlock();
                  if (e.key === "Escape" && !busy) lock();
                }} />
              <button className="button primary" type="button" onClick={() => void unlock()}
                disabled={busy !== null}>{busy ? "读取中…" : "查看明细"}</button>
              <button className="button" type="button" disabled={busy !== null} onClick={lock}>取消</button>
            </div>
            <p id="key-note" className="audit-note">密钥只用于这次读取。提交即清空，不存入浏览器。</p>
            {warning && <p className="audit-problem" role="alert">{warning}</p>}
          </div>}
      </>}
    </section>
  </div>;
}
