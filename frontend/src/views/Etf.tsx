"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import Link from "@/components/WorkspaceLink";
import { ArrowDown, ArrowLeft, ArrowLeftRight, ArrowUp, Bell, ChevronDown, ChevronRight, Maximize2, Minimize2, Search, Star, X } from "lucide-react";
import FundPeers from "@/components/FundPeers";
import { useSession } from "@/components/MarketProvider";
import { GroupTable, Heading, Message, PricePanel, Refresh, Segments } from "@/components/Investing";
import { amount, direction, localTime, number, percent, type Etfs, type EtfDisclosure, type EtfWatch, type Fund, type FundChart } from "@/lib/investing";
import { request } from "@/lib/api";
import { useBoard } from "@/lib/board";
import { fundFamilies, fundTokens, goldBenchmarks, isCrossBorder, matchesFund, resolveFundGroup } from "@/lib/fundDirectory";
import { chartBatchURL, fundChartKey, readFundChart, type ChartBatch } from "@/lib/fundCharts";
import { constrainedNetwork } from "@/lib/network";
import { refresh, useResource, useView } from "@/lib/resource";

const tabs = [["groups", "分组"], ["funds", "全部基金"], ["watch", "我的自选"]] as const;
const columns = [["price", "价格"], ["pct", "涨跌幅"], ["amount", "成交额"], ["ratio", "同期量比"]] as const;
type SortKey = typeof columns[number][0];
type View = {
  tab: typeof tabs[number][0]; group: string; search: string; code: string;
  sort: SortKey; desc: boolean;
};
const watchURL = "/api/etf-watch";
const authorize = () => window.dispatchEvent(new Event("zb:login"));
const normalize = (text: string) => text.normalize("NFKC").toUpperCase().trim().replace(/^(SH|SZ)(\d{6})$/, "$2.$1");

export default function EtfPage() {
  return <Suspense fallback={<Message text="读取 ETF 观察…" />}><Query /></Suspense>;
}

function Query() {
  const query = useSearchParams();
  const code = normalize(query.get("code") || "");
  const group = query.get("group") || "";
  // A new code updates the detail pane in place, leaving the current list and its scroll position intact.
  return <Board key={group} code={code} group={group} />;
}

function Board({ code, group }: { code: string; group: string }) {
  const resource = useBoard();
  const board = resource.data;
  const { data: session } = useSession();
  const allowed = session?.strategies.includes("long");
  const watches = useResource<{ items: EtfWatch[] }>(allowed ? watchURL : "", 30000);
  const byCode = useMemo(() => new Map(watches.data?.items.map(w => [w.symbol, w])), [watches.data]);
  const [stored, keep] = useView<View>("etf", { tab: "groups", group: "", code: "", search: "", sort: "amount", desc: true });
  const [entered, edit] = useState<View | null>(() => group
    ? { ...stored, group, tab: "funds", search: "", code: "" } : null);
  const list = entered || stored;
  const selectedGroup = resolveFundGroup(list.group, board?.groups);
  const [offlineCode, setOfflineCode] = useState<string | null>(null);
  const active = offlineCode ?? code;
  const [expandedFor, expand] = useState<string | null>(null);
  const expanded = expandedFor === active;
  const [volume, setVolume] = useState(false);
  const search = useRef<HTMLInputElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const detailPane = useRef<HTMLDivElement>(null);
  const origin = useRef<{ button: HTMLElement; top: number; scrollTop: number; scrollLeft: number } | null>(null);

  const terms = normalize(list.search);
  const filtered = useMemo(() => {
    const words = fundTokens(terms);
    const result = (board?.items || []).filter(f => {
      if (list.tab === "watch" && !byCode.has(f.thscode)) return false;
      return matchesFund(f, board?.profiles?.items[f.thscode], words, selectedGroup);
    });
    return result.sort((a, b) => {
      const x = a[list.sort], y = b[list.sort];
      if (x == null && y == null) return a.thscode.localeCompare(b.thscode);
      if (x == null || y == null) return x == null ? 1 : -1;
      return (list.desc ? y - x : x - y) || a.thscode.localeCompare(b.thscode);
    });
  }, [terms, board, byCode, selectedGroup, list.sort, list.desc, list.tab]);

  // Explicit links and peer choices can fall outside the previous filter. Show the
  // requested symbol in the list too, keeping the original list available for Back.
  const linked = active ? board?.items.find(f => f.thscode === active || f.thscode.slice(0, 6) === active) : undefined;
  const outside = linked && list.tab !== "groups" && !filtered.includes(linked);
  const view: View = outside ? { ...list, tab: "funds", group: "", search: linked.thscode }
    : { ...list, group: selectedGroup };
  const rows = outside ? [linked] : filtered;
  const selected = active ? linked : view.tab === "groups"
    ? board?.items.find(f => f.thscode === (view.code || board.anchor.thscode))
    : rows.find(f => f.thscode === view.code) ?? rows[0];
  const isAnchor = selected?.thscode === board?.anchor.thscode;
  // Only load archived series after entering a fund list. Keep live prices on the lighter board feed.
  const version = view.tab !== "groups" && board?.chart_version && !constrainedNetwork() ? board.chart_version : "";
  const { data: batch, refresh: loadCharts } = useResource<ChartBatch>(version ? chartBatchURL : "", 1800000);
  useEffect(() => {
    if (version && batch?.version && batch.version !== version) void loadCharts();
  }, [version, batch?.version, loadCharts]);
  const local = useMemo(() =>
    !isAnchor && selected && batch?.version === version && version ? readFundChart(batch, selected) : undefined,
    [isAnchor, selected, batch, version]);
  // A packed chart is instant. Wait for typing to stop before the single-symbol
  // fallback, unless the user has explicitly opened the fund.
  const key = selected && board && !isAnchor && !local ? fundChartKey(selected, board) : "";
  const preview = !active && terms ? key : "";
  const [settled, setSettled] = useState("");
  useEffect(() => {
    if (!preview) return;
    const timer = window.setTimeout(() => setSettled(preview), 350);
    return () => window.clearTimeout(timer);
  }, [preview, terms]);
  const detail = useResource<FundChart>(preview && preview !== settled ? "" : key, 600000);
  const chart = isAnchor ? board?.anchor : local || detail.data;
  const reload = () => Promise.all([resource.refresh(), detail.refresh(), watches.refresh()]);

  // The archive has a hash router. Its local selections should never rewrite the file URL.
  function navigate(symbol: string) {
    if (location.hash.startsWith("#/")) return setOfflineCode(symbol);
    const url = new URL(location.href);
    url.hash = "";
    if (symbol) url.searchParams.set("code", symbol);
    else url.searchParams.delete("code");
    if (symbol && !active) history.pushState({ fromFundList: true }, "", url);
    else history.replaceState({ fromFundList: Boolean(symbol && history.state?.fromFundList) }, "", url);
  }
  function remember(next: View) {
    keep(next);
    if (entered) edit(next);
  }
  function change(patch: Partial<View>) {
    const next = { ...view, ...patch };
    if (patch.group && patch.group !== view.group) next.code = "";
    else if (linked) next.code = linked.thscode;
    remember(next);
    results.current?.querySelector(".table-scroll")?.scrollTo(0, 0);
    if (active && ("search" in patch || "group" in patch || "tab" in patch)) {
      origin.current = null;
      if (expanded) expand("");
      navigate("");
    }
  }
  function choose(item: Fund, button?: HTMLElement) {
    if (button) {
      const table = button.closest(".table-scroll");
      origin.current = { button, top: window.scrollY, scrollTop: table?.scrollTop ?? 0, scrollLeft: table?.scrollLeft ?? 0 };
    }
    if (filtered.includes(item)) remember({ ...list, code: item.thscode });
    if (active === item.thscode) {
      expand(null);
      window.scrollTo({ top: 0, behavior: "instant" });
      detailPane.current?.focus({ preventScroll: true });
    } else navigate(item.thscode);
  }
  function back() {
    if (!outside) remember({ ...list, code: selected?.thscode || "" });
    if (!origin.current && results.current) origin.current = { button: results.current, top: 0, scrollTop: 0, scrollLeft: 0 };
    if (history.state?.fromFundList) history.back();
    else navigate("");
  }
  const available = !!board;
  const families = board ? fundFamilies(board) : [];
  useLayoutEffect(() => {
    if (!available) return;
    if (active) {
      const disclosure = location.hash.endsWith("#disclosure") && document.getElementById("disclosure");
      if (disclosure) {
        disclosure.focus({ preventScroll: true });
        disclosure.scrollIntoView({ block: "start", behavior: "instant" });
        return;
      }
      window.scrollTo({ top: 0, behavior: "instant" });
      if (!results.current?.offsetWidth || !results.current.contains(document.activeElement)) {
        detailPane.current?.focus({ preventScroll: true });
      }
    } else if (origin.current) {
      const { button, top, scrollTop, scrollLeft } = origin.current;
      origin.current = null;
      window.scrollTo({ top, behavior: "instant" });
      // A peer outside the filter temporarily replaces the original row.
      const target = button.isConnected ? button : document.getElementById(button.id) || results.current;
      target?.closest(".table-scroll")?.scrollTo(scrollLeft, scrollTop);
      target?.focus({ preventScroll: true });
      if (target !== results.current) target?.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    } else if (group) window.scrollTo({ top: 0, behavior: "instant" });
  }, [active, available, group]);

  function filter(value: string) {
    const switching = Boolean(active && !results.current?.offsetWidth);
    const tab = !switching && view.tab === "watch" && allowed ? "watch" : "funds";
    change({ tab, group: switching ? "" : view.group, search: value });
  }
  function handleResultsKey(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing || event.altKey || event.metaKey || event.ctrlKey) return;
    if (!["ArrowDown", "ArrowUp", "Enter", "Home", "End"].includes(event.key)) return;
    const buttons = Array.from(results.current?.querySelectorAll<HTMLButtonElement>(".fund-name, .group-table .table-link") || []);
    if (event.target === search.current && event.key === "Enter" && view.search.trim() && rows[0]) {
      event.preventDefault();
      const row = selected ?? rows[0];
      choose(row, buttons[rows.indexOf(row)]);
      return;
    }
    const index = buttons.indexOf(event.target as HTMLButtonElement);
    if (index >= 0 && (event.key === "Home" || event.key === "End")) {
      event.preventDefault();
      buttons.at(event.key === "Home" ? 0 : -1)?.focus();
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    if (index < 0 && event.target !== search.current) return;
    const target = event.key === "ArrowDown" ? buttons[index + 1] : index === 0 ? search.current : buttons[index - 1];
    if (target) {
      event.preventDefault();
      target.focus();
    }
  }
  const unavailable = view.tab === "watch" && !allowed;
  return <div className="stack etf">
    <Heading title="ETF 观察" subtitle={board?.date ? board.date + " · " + board.slot + (board.slot === "15:00" ? " 收盘" : " 盘中抽样") : "同步行情中"}>
      <Refresh run={reload} busy={resource.busy} />
    </Heading>
    {(resource.error || board?.error || board?.stale) &&
      <div className="warning" role="status">{resource.error || board?.error || "交易日或报价时间待核验，以下为最近快照"}</div>}
    {board ? <>
      {watches.error && <div className="warning" role="status">{watches.error} · 自选状态待核验</div>}
      {active && !selected && <div className="warning">当前目录没有此基金<button className="text-btn" onClick={back}>重置选择</button></div>}
      <div className="fund-work" data-detail={!!(selected && active)} data-expanded={expanded}>
        <section className="panel list-panel fund-directory" id="etf-list" aria-label="基金清单" onKeyDown={handleResultsKey}>
          <div className="fund-lookup">
            <button type="button" className="text-btn fund-back" onClick={back}><ArrowLeft />返回列表</button>
            <label className="search"><Search aria-hidden /><input ref={search} type="search" aria-label="搜索基金"
              placeholder="代码、名称或跟踪标的" aria-describedby="fund-search-help"
              autoComplete="off" enterKeyHint="search" value={view.search}
              onFocus={e => { if (!results.current?.offsetWidth) e.currentTarget.select(); }}
              onChange={e => filter(e.target.value)} /></label>
            <span className="sr-only" id="fund-search-help">输入后自动筛选，可用上下方向键选择，按回车查看基金详情。</span>
            <button type="button" className="button fund-expand" aria-expanded={expanded} disabled={!selected && !expanded}
              onClick={() => expand(expanded ? null : active)}>{expanded ? <><Minimize2 />收起清单</> : <><Maximize2 />展开清单</>}</button>
          </div>
          <div className="fund-results" ref={results} tabIndex={-1}>
            <Segments items={tabs} value={view.tab} label="ETF 列表"
              set={tab => change({ tab, search: "", group: "" })} />
            {selected && view.tab === "groups" && <button className="fund-current" type="button" onClick={e => choose(selected, e.currentTarget)}>
              <span>{selected.name} <small>{selected.thscode}</small></span>
              <span className="text-btn">查看行情<ChevronRight /></span>
            </button>}
            {view.tab === "groups" ? <>
              <div className="fund-count muted">
                <span>{board.refreshing && "同步中 · "}{board.covered} / {board.items.length} 只有效 · {board.groups.length} 组{board.retired > 0 && " · " + board.retired + " 只清算"}</span>
                {!!families.length && <div className="fund-families" role="group" aria-label="按类别浏览">
                  {families.map(name => <button key={name} className="text-btn" type="button"
                    onClick={() => change({ group: name, search: "", tab: "funds" })}>{name} ETF<ChevronRight /></button>)}
                </div>}
              </div>
              <GroupTable board={board} choose={g => {
                change({ group: g.name, tab: "funds" });
                requestAnimationFrame(() => results.current?.querySelector<HTMLButtonElement>(".fund-name")?.focus({ preventScroll: true }));
              }} />
            </> : unavailable ?
              <div className="empty">自选和提醒请使用在线工作台。<button className="text-btn" onClick={authorize}>查看说明</button></div> :
            <>
              <div className="tools fund-filters">
                <select aria-label="筛选分组" value={view.group} onChange={e => change({group:e.target.value})}>
                  <option value="">全部分组</option>
                  <option value="research">年化研究标的</option>
                  {families.map(name => <option key={name} value={name}>全部{name} ETF</option>)}
                  {board.groups.map(g => <option key={g.name}>{g.name}</option>)}
                </select>
                {(view.search.trim() || view.group) && <button className="text-btn" onClick={() => change({group:"",search:""})}><X />清除筛选</button>}
                <span className="muted" role="status">{rows.length} 只</span>
                {rows.length > 0 && <button type="button" className="text-btn fund-columns" aria-controls="fund-quotes"
                  onClick={() => setVolume(!volume)}><ArrowLeftRight />{volume ? "看涨跌" : "看量比"}</button>}
              </div>
              {rows.length ? <div className="table-scroll" tabIndex={0} aria-label="基金行情列表">
                <table className="clean-table funds" id="fund-quotes" data-volume={volume}>
                  <thead><tr><th>基金 / 代码</th>
                    {columns.map(([name, label]) => <th key={name} aria-sort={view.sort !== name ? "none" : view.desc ? "descending" : "ascending"}>
                      <button onClick={() => change({sort:name,desc:view.sort !== name || !view.desc})}>
                        {label}{view.sort === name && (view.desc ? <ArrowDown /> : <ArrowUp />)}
                      </button>
                    </th>)}
                    <th>基线成交额</th><th>分组</th>
                  </tr></thead>
                  <tbody>{rows.map(row => <tr key={row.thscode} data-family={row.family} data-selected={selected === row}
                    onClick={e => choose(row, e.currentTarget.querySelector("button") ?? undefined)}>
                    <td><button type="button" className="fund-name" id={"fund-row-" + row.thscode} aria-current={selected === row || undefined}>
                      {byCode.has(row.thscode) && <Star fill="currentColor" aria-label="已自选" />}
                      {row.name}<small>{row.thscode}{row.research && " · 研究标的"}{row.retirement ? " · 停牌清算" : row.price == null && (row.last_date ? " · 截至 " + row.last_date : " · 暂缺")}</small>
                    </button>{row.group !== view.group && <small className="fund-row-group">分组 · {row.group}</small>}</td>
                    <td>{number(row.price,3)}</td><td className={direction(row.pct)}>{percent(row.pct)}</td>
                    <td>{amount(row.amount)}<small className="fund-row-base">基线 {amount(row.base)}</small></td>
                    <td>{row.ratio == null ? "—" : number(row.ratio) + "×"}</td>
                    <td>{amount(row.base)}</td><td>{row.group}</td>
                  </tr>)}</tbody>
                </table>
              </div> : <Message text={view.tab === "watch" && !watches.data && !watches.error ? "读取自选…" :
                view.tab === "watch" && !byCode.size ? "尚无自选。在基金详情中点击「加入自选」。" : "没有匹配的基金"} />}
              {!rows.length && (view.group || view.tab === "watch") &&
                <button className="button more" onClick={() => change({group:"",tab:"funds"})}>
                  {terms ? "在全部基金中搜索" : "查看全部基金"}</button>}
            </>}
          </div>
        </section>
        {selected && <div className="stack fund-detail" id="etf-detail" ref={detailPane} tabIndex={-1} role="region" aria-label={selected.name + " 基金详情"}>
          <PricePanel key={"price-" + selected.thscode} row={selected} chart={chart} detail
            loading={isAnchor ? !chart?.points?.length && board.refreshing : !chart && !detail.error}
            status={detail.error || (chart?.points.length ? "日线截至 " + chart.points.at(-1)![0] + " · " + chart.source :
              board.refreshing || (!isAnchor && !chart) ? "正在同步日线" : "暂无日线")} />
          <FundInfo key={"info-" + selected.thscode} row={selected} board={board} watch={byCode.get(selected.thscode)}
            canSee={!!allowed} canWrite={!!(allowed && session?.actions.includes("write"))}
            loaded={Boolean(watches.data) && !watches.error} />
          <FundPeers key={board.profiles?.items[selected.thscode]?.target} board={board} current={selected} choose={choose} />
          {(selected.research || (isCrossBorder(selected) && selected.family !== "港股")) &&
            <Disclosure key={selected.thscode} fund={selected} info={board.disclosures?.[selected.thscode]} />}
        </div>}
      </div>
      <p className="footnote">股票 ETF 目录更新于 {board.catalog_date}，按名称匹配分组，另含黄金现货、分期限及基准的国债、标普 500 和纳斯达克 100 ETF。{board.profiles && "跟踪标的与费率核对日期见基金详情。"}分组涨跌按有效成交额加权。
        同期量比使用可比基金的成交额之和，基线为 {board.previous_date || "上一交易日"} {board.slot}。
        盘中每 10 分钟抽样，同花顺扶摇优先，腾讯行情补全。前一交易日优先取同刻快照，缺失时取与日线核对过的东财或腾讯分时累计额，偏差超过 60 秒留空。
        {board.turnover_count > 0 && "已核对 " + board.turnover_count + " 只基金的两日分时成交额。"}成交额不代表资金净流入。</p>
    </> : <Message text={resource.error || "正在读取分组与日线…"} action={resource.error ? resource.refresh : undefined} />}
  </div>;
}

function FundInfo({ row, board, watch, canSee, canWrite, loaded }: {
  row: Fund; board: Etfs; watch?: EtfWatch; canSee: boolean; canWrite: boolean; loaded: boolean;
}) {
  const [busy, pending] = useState(false);
  const [status, note] = useState("");
  const [editing, setEditing] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const move = watch?.move_pct ?? 2;
  const ratio = watch?.volume_ratio ?? 1.5;
  useLayoutEffect(() => {
    if (editing) form.current?.scrollIntoView({ block: "nearest", behavior: "instant" });
  }, [editing]);
  async function update(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    const fields = event && new FormData(event.currentTarget);
    const thresholds = fields && { move_pct:Number(fields.get("pct") ?? move), volume_ratio:Number(fields.get("ratio") ?? ratio) };
    pending(true);
    note("");
    try {
      await request(watchURL + "/" + row.thscode, fields ? { method:"PUT", body:JSON.stringify(thresholds) } : {method:"DELETE"});
      await refresh(watchURL, true);
      setEditing(false);
      note(fields ? "已保存自选与提醒阈值" : "已移出自选");
    } catch { note("未能保存，请核对权限与阈值后重试"); }
    finally { pending(false); }
  }
  if (row.retirement) return <section className="panel fund-info">
    <div className="row-between wrap"><h2>{row.group}</h2><span className="tag neutral">已停牌</span></div>
    <p>{row.name} 自 {row.retirement.halted} 停牌，于 {row.retirement.liquidation} 进入清算程序，不再复牌。</p>
    <p className="footnote">仅保留历史行情，已停止采样和异动提醒。该基金不参与当前成交额和涨跌统计。</p>
    <a className="text-btn source-link" href={row.retirement.url} rel="noopener noreferrer" target="_blank">{row.retirement.source} ↗</a>
    {canWrite && watch && <button type="button" className="button" onClick={() => update()} disabled={busy}>移出自选</button>}
    {status && <p role="status" className="footnote">{status}</p>}
  </section>;
  return <section className="panel fund-info">
    <div className="fund-figures">
      <div><h2>{row.group}</h2><span className="muted">{row.sampled ? "盘中优先采样" : "盘中补充采样"}</span></div>
      <dl className="facts">
        <div><dt>同期量比</dt><dd>{row.ratio == null ? "—" : number(row.ratio) + "×"}</dd></div>
        <div><dt>基线成交额</dt><dd>{amount(row.base)}</dd></div>
      </dl>
    </div>
    <div className="footnote">{row.price == null ? "当前时点无报价，未计入统计" : (row.source + " · " + (row.timestamp ? localTime(row.timestamp,true) : board.date + " " + board.slot))}
      {row.base_source && <span>基线来自{row.base_source} · {localTime(row.base_timestamp || undefined, true)}</span>}</div>
    {row.family === "国债" && row.group.includes("30年") && <p className="footnote">按跟踪指数划分国债 ETF。两只 30 年国债 ETF 分别跟踪中债和上证指数，单独统计。</p>}
    {goldBenchmarks.has(row.group) && <p className="footnote">跟踪{goldBenchmarks.get(row.group)}。同标的比较仅包括采用这一基准的基金。</p>}
    {row.family === "港股" ?
      <a className="warning" href={"https://fundf10.eastmoney.com/jjgg_" + row.thscode.slice(0, 6) + ".html"}
        target="_blank" rel="noopener noreferrer">内地与香港休市日可能不同，留意汇率和折溢价。查看基金公告 ↗</a>
      : isCrossBorder(row) && <a className="warning" href="#disclosure">跨境 ETF 有交易时差和溢价风险，查看公告与净值<ChevronRight /></a>}
    <hr />
    {canWrite && loaded ? <form ref={form} key={JSON.stringify(watch)} onSubmit={update}>
      <div className="tools fund-actions">
        {!editing && !watch && <button className="button primary" disabled={busy}><Star />加入自选</button>}
        {watch && <span className="fund-saved"><Star fill="currentColor" />已自选</span>}
        <button type="button" className="text-btn" disabled={busy} aria-expanded={editing}
          onClick={() => setEditing(!editing)}>提醒阈值 <span>±{move}% · 量比 {ratio}×</span><ChevronDown /></button>
        {watch && <button type="button" className="text-btn" disabled={busy} onClick={() => update()}>移出自选</button>}
      </div>
      {editing && <>
        <div className="tools">
          <label>涨跌幅绝对值 %<input name="pct" type="number" min="0.1" max="30" step="0.01" required defaultValue={move} /></label>
          <label>同期量比 ×<input name="ratio" type="number" min="1.01" max="100" step="0.01" required defaultValue={ratio} /></label>
        </div>
        <div className="tools">
          <button className="button primary" disabled={busy}>{watch ? "保存阈值" : "加入自选"}</button>
          <button type="button" className="text-btn" disabled={busy} onClick={() => setEditing(false)}>取消</button>
        </div>
      </>}
    </form> : canSee ? <p className="muted">{!loaded ? "等待自选同步" : watch ?
      "已自选 · 涨跌幅 ±" + watch.move_pct + "% · 量比 " + watch.volume_ratio + "×" : "当前账户只能查看自选"}</p> :
      <button className="button" onClick={authorize}><Star />自选功能说明</button>}
    {status && <p role="status" className="footnote">{status}</p>}
    <div className="tools fund-links">
      <Link href="/alerts" className="text-btn"><Bell />订阅 ETF 提醒<ChevronRight /></Link>
      {row.research && <Link className="text-btn" href={`/research?fund=${encodeURIComponent(row.thscode)}#forward`}>查看年化模型配置<ChevronRight /></Link>}
      {row.supplement && <>
        <Link prefetch={false} className="text-btn" href="/research#diversification">跨市场分散<ChevronRight /></Link>
        <Link prefetch={false} className="text-btn" href="/research#replication">同指数复核<ChevronRight /></Link>
      </>}
    </div>
  </section>;
}

function Disclosure({ fund, info }: { fund: Fund; info?: EtfDisclosure }) {
  const items = info?.notices || [];
  const latest = items[0]?.date;
  const headlines = items.filter(item => item.date === latest);
  const others = items.slice(headlines.length);
  const basis = info?.basis;
  const notice = (item: typeof items[number]) => <li key={item.id}>
    <span>{item.date} · {item.tags.join("、")}</span>
    <a href={item.url} target="_blank" rel="noopener noreferrer">{item.title} ↗</a>
  </li>;
  return <section id="disclosure" tabIndex={-1} className="panel disclosure" aria-label={fund.name + " 公告与单位净值"}>
    <div>
      <div className="row-between wrap"><h2>收盘价与单位净值</h2><span className="tag neutral">事后比较</span></div>
      {basis ? <>
        <dl className="valuation">
          <div><dt>收盘价</dt><dd>{number(basis.close,3)}</dd></div>
          <div><dt>单位净值</dt><dd>{number(basis.nav,4)}</dd></div>
          <div><dt>价差率</dt><dd>{percent(basis.gap_pct)}</dd></div>
        </dl>
        <p className="footnote">{basis.day} · {basis.source || "东方财富"}不复权收盘价，与同花顺扶摇同日单位净值比较。净值公布有时滞，
          {isCrossBorder(fund) && "跨境交易还有时差，"}不能当作实时溢价。</p>
      </> : <p className="footnote">暂时没有可按日期配对的收盘价和单位净值。</p>}
      {info?.nav_attempt && info.nav_attempt !== info.nav_checked && <p className="footnote">本次净值未核实，等待更新。</p>}
    </div>
    <div>
      <div className="row-between wrap"><h2>基金风险公告</h2>
        {(fund.research || fund.supplement) && <Link className="text-btn" href="/alerts"><Bell />订阅公告</Link>}</div>
      {headlines.length > 0 && <ul>{headlines.map(notice)}</ul>}
      {others.length > 0 && <details><summary>另有 {others.length} 份较早公告</summary><ul>{others.map(notice)}</ul></details>}
      {info?.checked && <p className="footnote">{items.length ? "请按原文核实生效日期和交易时段。" : "最近一次核对未匹配到相关公告。"}
        天天基金 · {localTime(info.checked, true)} 核对。仅筛选近期 20 份公告中 14 天内的停复牌、折溢价、清算及份额变动标题。</p>}
      {(!info?.checked || info.checked !== info.attempt) && <p className="footnote">最新公告列表待核实。</p>}
    </div>
  </section>;
}
