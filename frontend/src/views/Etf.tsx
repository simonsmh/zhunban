"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState, type FormEvent } from "react";
import Link from "@/components/WorkspaceLink";
import { ArrowDown, ArrowUp, Bell, ChevronRight, Search, Star, X } from "lucide-react";
import FundPeers from "@/components/FundPeers";
import { useSession } from "@/components/MarketProvider";
import { GroupTable, Heading, Message, PricePanel, Refresh, Segments } from "@/components/Investing";
import { amount, direction, localTime, number, percent, type Etfs, type EtfDisclosure, type EtfWatch, type Fund, type FundChart } from "@/lib/investing";
import { request } from "@/lib/api";
import { useBoard } from "@/lib/board";
import { chartBatchURL, readFundChart, type ChartBatch } from "@/lib/fundCharts";
import { constrainedNetwork } from "@/lib/network";
import { refresh, useResource, useView } from "@/lib/resource";

const tabs = [["groups", "分组"], ["funds", "全部基金"], ["watch", "我的自选"]] as const;
const columns = [["price", "价格"], ["pct", "涨跌幅"], ["amount", "成交额"], ["ratio", "同期量比"]] as const;
type SortKey = typeof columns[number][0];
type View = {
  tab: typeof tabs[number][0]; group: string; search: string; code: string;
  sort: SortKey; desc: boolean; limit: number;
};
const watchURL = "/api/etf-watch";
const authorize = () => window.dispatchEvent(new Event("zb:login"));

export default function EtfPage() {
  return <Suspense fallback={<Message text="读取 ETF 观察…" />}><Query /></Suspense>;
}

function Query() {
  const query = useSearchParams();
  const code = query.get("code") || "";
  const group = query.get("group") || "";
  return <Board key={JSON.stringify([code, group])} code={code} group={group} />;
}

function Board({ code, group }: { code: string; group: string }) {
  const resource = useBoard();
  const board = resource.data;
  const { data: session } = useSession();
  const allowed = session?.strategies.includes("long");
  const watches = useResource<{ items: EtfWatch[] }>(allowed ? watchURL : "", 30000);
  const byCode = useMemo(() => new Map(watches.data?.items.map(w => [w.symbol, w])), [watches.data]);
  const [stored, keep] = useView<View>("etf", { tab: "groups", group: "", code: "", search: "", sort: "amount", desc: true, limit: 24 });
  const [entered, edit] = useState<View | null>(() => (code || group)
    ? { ...stored, code, group, tab: group ? "funds" : "groups", search: "", limit: 24 } : null);
  const view = entered || stored;
  function change(patch: Partial<View>) {
    const next = { ...view, ...patch };
    keep(next);
    if (entered) edit(next);
  }
  const selected = board?.items.find(f => f.thscode === (view.code || board.anchor.thscode));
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
  // While the pack is in flight, or in data-saving mode, fetch this chart independently.
  const asOf = selected?.last_date || (board?.slot === "15:00" ? board.date : board?.previous_date);
  const key = selected && !isAnchor && !local ? "/api/etfs/" + selected.thscode + "?as_of=" + (asOf || "")
    + "&minutes=" + (board?.turnover_as_of || "") + "-" + (board?.turnover_count || 0) : "";
  const available = Boolean(board);
  useEffect(() => {
    if (!available || (!group && !code)) return;
    const target = location.hash === "#disclosure" && document.getElementById("disclosure")
      ? "disclosure" : group ? "etf-list" : "etf-detail";
    const frame = requestAnimationFrame(() => document.getElementById(target)
      ?.scrollIntoView({ block: "start", behavior: "instant" }));
    return () => cancelAnimationFrame(frame);
  }, [available, group, code]);
  const detail = useResource<FundChart>(key, 600000);
  const chart = isAnchor ? board?.anchor : local || detail.data;
  const query = view.search.normalize("NFKC").trim().toUpperCase();
  const rows = useMemo(() => {
    const result = (board?.items || []).filter(f =>
      (view.tab !== "watch" || byCode.has(f.thscode)) &&
      (view.group === "research" ? f.research : !view.group || view.group === f.group) &&
      (!query || (f.thscode + " " + f.name + " " + f.group).toUpperCase().includes(query)));
    return result.sort((a, b) => {
      const x = a[view.sort], y = b[view.sort];
      if (x == null && y == null) return a.thscode.localeCompare(b.thscode);
      if (x == null || y == null) return x == null ? 1 : -1;
      return (view.desc ? y - x : x - y) || a.thscode.localeCompare(b.thscode);
    });
  }, [query, board, byCode, view.group, view.sort, view.desc, view.tab]);
  const reload = () => Promise.all([resource.refresh(), detail.refresh(), watches.refresh()]);
  const choose = (item: Fund) => {
    change({ code: item.thscode });
    document.getElementById("etf-detail")?.scrollIntoView({ block: "start" });
  };
  return <div className="stack etf">
    <Heading title="ETF 观察" subtitle={board?.date ? board.date + " · " + board.slot + (board.slot === "15:00" ? " 收盘" : " 盘中抽样") : "同步行情中"}>
      <Refresh run={reload} busy={resource.busy} />
    </Heading>
    {(resource.error || board?.error || board?.stale) &&
      <div className="warning" role="status">{resource.error || board?.error || "交易日或报价时间待核验，以下为最近快照"}</div>}
    {board ? <>
      {view.code && !selected && <div className="warning">当前目录没有此基金<button className="text-btn" onClick={() => change({code: ""})}>重置选择</button></div>}
      {selected && <div className="overview-grid" id="etf-detail">
        <PricePanel key={"price-" + selected.thscode} row={selected} chart={chart} detail
          loading={isAnchor ? !chart?.points?.length && board.refreshing : !chart && !detail.error}
          status={detail.error || (chart?.points.length ? "日线截至 " + chart.points.at(-1)![0] + " · " + chart.source :
            board.refreshing || (!isAnchor && !chart) ? "正在同步日线" : "暂无日线")} />
        <FundInfo key={"info-" + selected.thscode} row={selected} board={board} watch={byCode.get(selected.thscode)}
          canSee={!!allowed} canWrite={!!(allowed && session?.actions.includes("write"))}
          loaded={Boolean(watches.data) && !watches.error} />
      </div>}
      {selected && (selected.research || selected.supplement) &&
        <Disclosure key={selected.thscode} fund={selected} info={board.disclosures?.[selected.thscode]} />}
      {selected && <FundPeers board={board} current={selected} choose={choose} />}
      <section className="panel list-panel" id="etf-list">
        <div className="row-between wrap">
          <Segments items={tabs} value={view.tab} label="ETF 列表"
            set={tab => change({tab, search:"", group:"", limit:24})} />
          <span className="muted">{board.refreshing && "同步中 · "}{board.covered} / {board.items.length} 只有效 · {board.groups.length} 组{board.retired > 0 && " · " + board.retired + " 只清算"}</span>
        </div>
        {watches.error && <div className="warning">{watches.error} · 自选状态待核验</div>}
        {view.tab === "groups" ? <GroupTable board={board} choose={g => change({ group:g.name, tab:"funds", limit:24 })} /> :
          view.tab === "watch" && !allowed ?
            <div className="empty">自选和提醒请使用在线工作台。<button className="text-btn" onClick={authorize}>查看说明</button></div> :
          <>
            <div className="tools">
              <label className="search"><Search /><input type="search" aria-label="搜索基金" placeholder="基金简称或代码"
                value={view.search} onChange={e => change({search: e.target.value, limit:24})} /></label>
              <select aria-label="筛选分组" value={view.group} onChange={e => change({group:e.target.value,limit:24})}>
                <option value="">全部分组</option>
                <option value="research">年化研究标的</option>
                {board.groups.map(g => <option key={g.name}>{g.name}</option>)}
              </select>
              {(query || view.group) && <button className="text-btn" onClick={() => change({group:"",search:"",limit:24})}><X />清除筛选</button>}
              <span className="muted">{rows.length} 只</span>
            </div>
            {rows.length ? <div className="table-scroll"><table className="clean-table funds">
              <thead><tr><th>基金 / 代码</th><th>分组</th>
                {columns.map(([name, label]) => <th key={name} aria-sort={view.sort !== name ? "none" : view.desc ? "descending" : "ascending"}>
                  <button onClick={() => change({sort:name,desc:view.sort !== name || !view.desc,limit:24})}>
                    {label}{view.sort === name && (view.desc ? <ArrowDown /> : <ArrowUp />)}
                  </button>
                </th>)}
                <th>基线成交额</th>
              </tr></thead>
              <tbody>{rows.slice(0, view.limit).map(row => <tr key={row.thscode} data-selected={selected === row}>
                <td><button className="fund-name" onClick={() => choose(row)}>
                  {byCode.has(row.thscode) && <Star fill="currentColor" aria-label="已自选" />}
                  {row.name}<small>{row.thscode}{row.research && " · 研究标的"}{row.retirement ? " · 停牌清算" : row.price == null && (row.last_date ? " · 截至 " + row.last_date : " · 暂缺")}</small>
                </button></td>
                <td>{row.group}</td><td>{number(row.price,3)}</td><td className={direction(row.pct)}>{percent(row.pct)}</td>
                <td>{amount(row.amount)}</td><td>{row.ratio == null ? "—" : number(row.ratio) + "×"}</td>
                <td>{amount(row.base)}</td>
              </tr>)}</tbody>
            </table></div> : <Message text={view.tab === "watch" && !watches.data && !watches.error ? "读取自选…" :
              view.tab === "watch" && !byCode.size ? "尚无自选。在基金详情设置提醒阈值并加入自选。" : "没有匹配的基金"} />}
            {view.limit < rows.length && <button className="button more" onClick={() => change({limit:view.limit + 40})}>
              再显示 {Math.min(40,rows.length - view.limit)} 只</button>}
          </>}
        <p className="footnote">股票 ETF 目录更新于 {board.catalog_date}，按名称匹配分组，另含黄金、国债和跨境宽基 ETF。{board.profiles && "跟踪标的与两项费率核对于 " + board.profiles.as_of + "。"}分组涨跌按有效成交额加权。
          同期量比使用可比基金的成交额之和，基线为 {board.previous_date || "上一交易日"} {board.slot}。
          盘中每 10 分钟抽样，同花顺扶摇优先，腾讯行情补全。前一交易日优先取同刻快照，缺失时取与日线核对过的东财或腾讯分时累计额，偏差超过 60 秒留空。
          {board.turnover_count > 0 && "已核对 " + board.turnover_count + " 只基金的两日分时成交额。"}成交额不代表资金净流入。</p>
      </section>
    </> : <Message text={resource.error || "正在读取分组与日线…"} action={resource.error ? resource.refresh : undefined} />}
  </div>;
}

function FundInfo({ row, board, watch, canSee, canWrite, loaded }: {
  row: Fund; board: Etfs; watch?: EtfWatch; canSee: boolean; canWrite: boolean; loaded: boolean;
}) {
  const [busy, pending] = useState(false);
  const [status, note] = useState("");
  async function update(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    const fields = event && new FormData(event.currentTarget);
    const thresholds = fields && { move_pct:Number(fields.get("pct")), volume_ratio:Number(fields.get("ratio")) };
    pending(true);
    note("");
    try {
      await request(watchURL + "/" + row.thscode, fields ? { method:"PUT", body:JSON.stringify(thresholds) } : {method:"DELETE"});
      await refresh(watchURL, true);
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
  const sampled = row.sampled;
  return <section className="panel fund-info">
    <div className="row-between"><h2>{row.group}</h2>
      <span className="muted">{sampled ? "盘中优先采样" : "盘中补充采样"}</span></div>
    <dl className="facts">
      <div><dt>同期量比</dt><dd>{row.ratio == null ? "—" : number(row.ratio) + "×"}</dd></div>
      <div><dt>基线成交额</dt><dd>{amount(row.base)}</dd></div>
    </dl>
    <p className="footnote">{row.price == null ? "当前时点无报价，未计入统计" : (row.source + " · " + (row.timestamp ? localTime(row.timestamp,true) : board.date + " " + board.slot))}</p>
    {row.research && <Link className="text-btn" href="/research#forward">查看年化模型配置<ChevronRight /></Link>}
    {row.supplement && <>
      <a className="warning" href="#disclosure">跨境 ETF 有交易时差和溢价风险，查看公告与净值<ChevronRight /></a>
      <div className="tools"><Link prefetch={false} className="text-btn" href="/research#diversification">跨市场分散<ChevronRight /></Link>
        <Link prefetch={false} className="text-btn" href="/research#replication">同指数复核<ChevronRight /></Link></div>
    </>}
    {row.base_source && <p className="footnote">基线来自{row.base_source} · {localTime(row.base_timestamp || undefined, true)}</p>}
    <hr />
    {canWrite && loaded ? <form key={JSON.stringify(watch)} onSubmit={update}>
      <div className="tools">
        <label>涨跌幅绝对值 %<input name="pct" type="number" min="0.1" max="30" step="0.01" required defaultValue={watch?.move_pct ?? 2} /></label>
        <label>同期量比 ×<input name="ratio" type="number" min="1.01" max="100" step="0.01" required defaultValue={watch?.volume_ratio ?? 1.5} /></label>
      </div>
      <div className="tools">
        <button className="button" disabled={busy}><Star fill={watch ? "currentColor" : "none"} />{watch ? "保存阈值" : "加入自选"}</button>
        {watch && <button type="button" className="text-btn" disabled={busy} onClick={() => update()}>移出自选</button>}
      </div>
    </form> : canSee ? <p className="muted">{!loaded ? "等待自选同步" : watch ?
      "已自选 · 涨跌幅 ±" + watch.move_pct + "% · 量比 " + watch.volume_ratio + "×" : "当前账户只能查看自选"}</p> :
      <button className="button" onClick={authorize}><Star />自选功能说明</button>}
    {status && <p role="status" className="footnote">{status}</p>}
    <Link href="/alerts" className="text-btn"><Bell />订阅 ETF 提醒<ChevronRight /></Link>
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
  return <section id="disclosure" className="panel disclosure" aria-label={fund.name + " 公告与单位净值"}>
    <div>
      <div className="row-between wrap"><h2>收盘价与单位净值</h2><span className="tag neutral">事后比较</span></div>
      {basis ? <>
        <dl className="valuation">
          <div><dt>收盘价</dt><dd>{number(basis.close,3)}</dd></div>
          <div><dt>单位净值</dt><dd>{number(basis.nav,4)}</dd></div>
          <div><dt>价差率</dt><dd>{percent(basis.gap_pct)}</dd></div>
        </dl>
        <p className="footnote">{basis.day} · {basis.source || "东方财富"}不复权收盘价，与同花顺扶摇同日单位净值比较。净值公布有时滞，
          {fund.supplement && "跨境交易还有时差，"}不能当作实时溢价。</p>
      </> : <p className="footnote">暂时没有可按日期配对的收盘价和单位净值。</p>}
      {info?.nav_attempt && info.nav_attempt !== info.nav_checked && <p className="footnote">本次净值未核实，等待更新。</p>}
    </div>
    <div>
      <div className="row-between wrap"><h2>基金风险公告</h2>
        <Link className="text-btn" href="/alerts"><Bell />订阅公告</Link></div>
      {headlines.length > 0 && <ul>{headlines.map(notice)}</ul>}
      {others.length > 0 && <details><summary>另有 {others.length} 份较早公告</summary><ul>{others.map(notice)}</ul></details>}
      {info?.checked && <p className="footnote">{items.length ? "请按原文核实生效日期和交易时段。" : "最近一次核对未匹配到相关公告。"}
        天天基金 · {localTime(info.checked, true)} 核对。仅筛选近期 20 份公告中 14 天内的停复牌、折溢价、清算及份额变动标题。</p>}
      {(!info?.checked || info.checked !== info.attempt) && <p className="footnote">最新公告列表待核实。</p>}
    </div>
  </section>;
}
