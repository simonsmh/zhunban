"use client";

import React, { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  AlertOctagon,
  AlertTriangle,
  ArrowDown,
  CheckCircle2,
  ChevronDown,
  Clock3,
  ExternalLink,
  Plus,
  RefreshCw,
  Search,
  ScrollText,
  ShieldBan,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { api } from "@/lib/api";
import { auctionLabel } from "@/lib/auction";
import { entryLabels, entryState } from "@/lib/dataStatus";
import { reconcileWatchlistRemoval, useResource, refresh, invalidate } from "@/lib/resource";
import { fmtAlertTime } from "@/lib/format";
import { useMarket, useSession } from "@/components/MarketProvider";
import { Heading, Segments } from "@/components/Investing";
import { LocalKlineChart } from "@/components/LocalKlineChart";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { OrderbookDepth } from "@/components/OrderbookDepth";
import { fmtNumber, fmtSignedPct, fmtTimeShort, pctColorClass } from "@/lib/format";
import type { WatchlistCandidatesResponse, WatchlistItem, WatchlistResponse } from "@/lib/types";

const CANDIDATE_BATCH_STORAGE_KEY = "zhunban.watchlist.candidate-batch";
const triggerModes = [["MODE_A_SWEEP", "A扫板"], ["MODE_B_SEAL", "B回封"]] as const;

type PlanMessage = { text: string; warning?: boolean; recorded?: boolean; planId?: number };

function removalProblem(error: unknown) {
  const { status, detail, name } = (error ?? {}) as { status?: number; detail?: unknown; name?: string };
  if (status === 404 && detail === "预案标的不存在") return "当前工作区找不到这条预案（404），请核对最新列表。";
  if (status === 403 && detail === "请求来源未授权") return "当前访问来源未获授权（403），请从原站点打开。";
  if (status === 401 || status === 403) return `请核对当前账号的预案写入权限（${status}）。`;
  if (status === 405) return "服务未接受移出请求（405），请检查接口配置。";
  if (name === "TimeoutError") return "移出请求超时，请核对最新列表后再试。";
  return `未确认移出结果${status ? "（HTTP " + status + "）" : ""}，请核对最新列表后再试。`;
}

function PlanFeedback({ message }: { message: PlanMessage }) {
  return <div role="status" className={`flex flex-wrap items-center gap-2 px-4 py-2.5 rounded-xl border text-xs font-semibold animate-enter ${message.warning ? "bg-amber-50 border-amber-200 text-amber-800" : "bg-emerald-50 border-emerald-200 text-emerald-800"}`}>
    {message.warning ? <AlertTriangle className="w-4 h-4 shrink-0" /> : <CheckCircle2 className="w-4 h-4 shrink-0" />}
    <span>{message.text}</span>
    {message.recorded && <Link className="text-btn" href="/portfolio">查看持仓</Link>}
  </div>;
}

// A link from an alert can arrive before the current plan has loaded.
function PlanAnchor({ items }: { items: WatchlistItem[] }) {
  const code = useSearchParams().get("code");
  const match = items.find(item => item.stock_code === code);
  useEffect(() => {
    if (match?.id === undefined) return;
    const target = document.getElementById("plan-" + match.id);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "start" });
  }, [match?.id]);
  if (!code || !/^\d{6}$/.test(code) || match) return null;
  return <p role="status" className="muted">当前交易日的预案中没有 {code}。</p>;
}

function AuctionLine({ item, ready }: { item: WatchlistItem; ready: boolean }) {
  const label = auctionLabel(item, ready);
  return <span className="inline-flex flex-wrap items-baseline gap-x-1">
    09:25 竞价
    {item.auction_pct != null && <strong className={`font-num ${pctColorClass(item.auction_pct)}`}>
      {fmtSignedPct(item.auction_pct)}
    </strong>}
    {item.auction_quote_source && <span className="muted">{item.auction_quote_source}</span>}
    {label && <span>{label}</span>}
  </span>;
}

function PlanStatus({ data, writable, canRecord, ready, marketBlocked }: {
  data: WatchlistResponse;
  writable: boolean;
  canRecord: boolean;
  ready: boolean;
  marketBlocked: boolean;
}) {
  const count = data.items.length;
  const pending = data.items.filter(item => item.auction_status === "PENDING").length;
  const offHours = data.risk.cycle_label === "非交易时段";
  const status = !data.trade_date ? "交易日历待确认，暂缓添加预案" :
    offHours ? "非交易时段，暂停信号" :
    data.is_snapshot_delayed ? "行情延迟，暂停信号" :
    marketBlocked ? "大盘风控已暂停信号" :
    !data.auction_ready ? "竞价核对前暂停信号" :
    pending > 0 ? pending + " 只待竞价核对" :
    count ? "已核对竞价" : "可核对竞价";

  return <section className="panel plan-status" aria-labelledby="plan-heading">
    <div className="row-between wrap">
      <h2 id="plan-heading">当日预案<small>{count} 只</small></h2>
      <span className="muted"><Clock3 aria-hidden />{status}</span>
    </div>
    {!count ? <p>{writable ? "还没有预案。可从下方候选加入，或点“添加预案标的”搜索股票。" : "该账户暂无预案。"}</p> :
      <div className="row-between wrap">
        <p>{data.auction_ready ? "当前单票仓位上限 " + data.effective_single_cap + "%" :
          data.auction_auto ? "目标交易日 09:25 后自动获取竞价。" : "请在目标交易日 09:25 后核对竞价。"}{data.cooling_off_active && " 冷静期内单票上限减半。"}</p>
        <a href="#selected-plans" className="text-btn">查看预案明细<ArrowDown aria-hidden /></a>
      </div>}
    <p className="footnote">
      {pending > 0 && data.auction_ready && data.auction_auto && writable && "竞价涨幅自动获取，点“09:25 竞价核对”才会筛选预案。"}
      {!writable && data.trade_date && "当前账户不可修改预案。"}
      {!canRecord ? "当前账户不可记录持仓。" : <>
        {!count && !data.auction_ready && "目标交易日 09:25 后核对竞价。"}
        {count > 0 && data.auction_ready && !ready && !marketBlocked && !data.is_snapshot_delayed &&
          "正在等待账户和市场风控核验。"}
        竞价、盘口和风控通过后才能记录持仓，不会下单。
      </>}
      {" "}<Link className="text-btn" href="/logs" prefetch={false}><ScrollText aria-hidden />查看竞价日志</Link>
    </p>
    <Suspense fallback={null}><PlanAnchor items={data.items} /></Suspense>
  </section>;
}

function readCandidateBatchId(): string | null {
  try {
    return sessionStorage.getItem(CANDIDATE_BATCH_STORAGE_KEY);
  } catch {
    return null;
  }
}

function saveCandidateBatchId(id: string | null) {
  try {
    if (id) sessionStorage.setItem(CANDIDATE_BATCH_STORAGE_KEY, id);
    else sessionStorage.removeItem(CANDIDATE_BATCH_STORAGE_KEY);
  } catch {
    // The active page can still poll when session storage is unavailable.
  }
}

export default function WatchlistPage() {
  const { overview, refreshOverview } = useMarket();
  const { data: session } = useSession();
  const mayWrite = session?.actions.includes("write");
  const canRecord = session?.actions.includes("record");
  const { data, error } = useResource<WatchlistResponse>("/api/watchlist",
    overview?.risk.cycle_label === "非交易时段" ? 30000 : 3000);
  const writable = mayWrite && !!data?.trade_date;
  const [showAddModal, setShowAddModal] = useState(false);
  const stockInput = useRef<HTMLInputElement>(null);
  const sharesInput = useRef<HTMLInputElement>(null);
  const [targetId, setOrderTarget] = useState<number | null>(null);
  const orderTarget = data?.items.find(item => item.id === targetId);
  const riskState = data && entryState(data.risk, data.entry_status);
  const overviewState = overview && entryState(overview.risk, overview.entry_status);
  const blockedState = overviewState && overviewState !== "open" ? overviewState :
    riskState && riskState !== "open" ? riskState : null;
  const marketBlocked = blockedState !== null;
  const ready = !!(canRecord && !error && overview?.private_account && data && !marketBlocked && !data.is_snapshot_delayed);
  const eligible = (item: WatchlistItem) => Boolean(ready && item.live && !item.live.stale
    && !item.live.p0_blocked && item.live.status !== "REVERSE_VETO" && item.is_active
    && ["VALID", "WARN_HIGH_OPEN"].includes(item.auction_status));
  const [orderShares, setOrderShares] = useState("1000");
  const [orderError, setOrderError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [syncingAuction, setSyncingAuction] = useState(false);
  const [lookingUp, setLookingUp] = useState(false);
  const [expandedL5, setExpandedL5] = useState<Record<number, boolean>>({});
  const [feedback, setFeedback] = useState<PlanMessage | null>(null);
  const [removals, setRemovals] = useState<Record<number, true | string | undefined>>({});
  const [symbolMatches, setSymbolMatches] = useState<Array<{ stock_code: string; stock_name: string }>>([]);
  const [candidates, setCandidates] = useState<WatchlistCandidatesResponse | null>(null);
  const [candidatesLoading, setCandidatesLoading] = useState(true);
  const [candidatesError, setCandidatesError] = useState(false);
  const [selectedCandidates, setSelectedCandidates] = useState<string[]>([]);
  const [pendingCandidates, setPendingCandidates] = useState<string[]>([]);
  const [candidateBatchId, setCandidateBatchId] = useState<string | null>(null);
  const [batchFeedback, setBatchFeedback] = useState<{ text: string; errors?: Record<string, string>; joined?: boolean } | null>(null);
  const candidateRequest = useRef(0);
  const addCandidatePending = useRef(false);

  const [form, setForm] = useState({
    stock_code: "",
    stock_name: "",
    sector: "",
    board_position: "首板",
    prev_close: "",
    float_cap_yi: "",
    trigger_mode: "MODE_B_SEAL",
    reason_tag: "",
  });

  const load = useCallback(() => refresh("/api/watchlist", true), []);

  useEffect(() => {
    if (!feedback?.recorded) return;
    const clear = setTimeout(() => setFeedback(null), 5000);
    return () => clearTimeout(clear);
  }, [feedback]);

  const loadCandidates = useCallback(async () => {
    const request = ++candidateRequest.current;
    const result = await api.getWatchlistCandidates().catch(() => null);
    if (request !== candidateRequest.current) return;
    if (result) setCandidates(result);
    setCandidatesError(result === null);
    setCandidatesLoading(false);
  }, []);

  useEffect(() => {
    const start = setTimeout(loadCandidates, 0);
    return () => clearTimeout(start);
  }, [loadCandidates, data?.trade_date, overview?.trade_date, overview?.scenario, overview?.data_source, overview?.pools_source]);

  useEffect(() => {
    const resume = setTimeout(() => setCandidateBatchId(readCandidateBatchId()), 0);
    return () => clearTimeout(resume);
  }, []);

  useEffect(() => {
    if (!candidateBatchId) return;
    const id = candidateBatchId;
    let disposed = false;
    let retry: ReturnType<typeof setTimeout> | undefined;

    async function pollBatch() {
      try {
        const batch = await api.getWatchlistCandidateBatch(id);
        if (disposed) return;
        if (batch.results === null) {
          setPendingCandidates(batch.stock_codes);
          setBatchFeedback(null);
          retry = setTimeout(pollBatch, 1000);
          return;
        }

        const joined = new Set<string>();
        const errors: Record<string, string> = {};
        let added = 0;
        let existing = 0;
        for (const result of batch.results) {
          if ("error" in result) {
            errors[result.stock_code] = result.error;
          } else {
            joined.add(result.stock_code);
            if (result.already_added) existing++;
            else added++;
          }
        }
        setCandidates((previous) => previous && {
          ...previous,
          items: previous.items.map((item) => joined.has(item.stock_code) ? { ...item, in_watchlist: true } : item),
        });
        setSelectedCandidates((previous) => previous.filter((code) => !joined.has(code)));
        setBatchFeedback({ text: `新增 ${added} 只 · 已在预案 ${existing} 只 · 失败 ${Object.keys(errors).length} 只`, errors, joined: joined.size > 0 });
        saveCandidateBatchId(null);
        setCandidateBatchId(null);
        setPendingCandidates([]);
        void Promise.allSettled([load(), loadCandidates(), refreshOverview()]);
      } catch (error) {
        if (disposed) return;
        if ((error as { status?: number }).status === 404) {
          saveCandidateBatchId(null);
          setCandidateBatchId(null);
          setPendingCandidates([]);
          setBatchFeedback({ text: "未找到这批候选任务，请重新提交。" });
          return;
        }
        setBatchFeedback({ text: "暂时无法查询处理结果，将自动重试。" });
        retry = setTimeout(pollBatch, 3000);
      }
    }

    void pollBatch();
    return () => {
      disposed = true;
      clearTimeout(retry);
    };
  }, [candidateBatchId, load, loadCandidates, refreshOverview]);

  const handleAddCandidates = async (codes: string[]) => {
    if (addCandidatePending.current) return;
    const savedId = readCandidateBatchId();
    if (candidateBatchId || savedId) {
      if (!candidateBatchId) setCandidateBatchId(savedId);
      return;
    }
    addCandidatePending.current = true;
    setPendingCandidates(codes);
    setBatchFeedback(null);
    try {
      const batch = await api.startWatchlistCandidateBatch(codes);
      saveCandidateBatchId(batch.id);
      setCandidateBatchId(batch.id);
    } catch (error) {
      const detail = (error as { detail?: unknown }).detail;
      setPendingCandidates([]);
      setBatchFeedback({ text: typeof detail === "string" ? detail : "提交候选失败，请稍后重试。" });
    } finally {
      addCandidatePending.current = false;
    }
  };

  const handleToggleMode = async (item: WatchlistItem, nextMode: "MODE_A_SWEEP" | "MODE_B_SEAL") => {
    if (item.trigger_mode === nextMode) return;
    if (feedback?.planId === item.id && feedback.warning) setFeedback(null);
    try {
      await api.updateWatchlist(item.id, { trigger_mode: nextMode });
      await load();
    } catch { setFeedback({ text: "模式未更新，请重试。", warning: true, planId: item.id }); }
  };

  const handleDelete = async (item: WatchlistItem) => {
    const { id, stock_code } = item;
    if (!writable || removals[id] === true) return;
    setRemovals(prev => ({ ...prev, [id]: true }));
    if (feedback?.planId === id && feedback.warning) setFeedback(null);
    let problem: string | undefined;
    try {
      await api.deleteWatchlist(id);
    } catch (error) {
      problem = removalProblem(error);
      const status = (error as { status?: number } | null)?.status;
      if (status === 401 || status === 403 || status === 404) invalidate("/api/session");
    }
    if (!problem) {
      setCandidates(prev => prev && { ...prev, items: prev.items.map(row =>
        row.stock_code === stock_code ? { ...row, in_watchlist: false } : row) });
    }
    void Promise.allSettled([loadCandidates(), refreshOverview()]);
    const stillListed = await reconcileWatchlistRemoval(item, !problem);
    setRemovals(prev => {
      const next = { ...prev };
      if (stillListed && problem) next[id] = problem;
      else delete next[id];
      return next;
    });
  };

  const handleSyncAuction = async () => {
    setSyncingAuction(true);
    setFeedback(null);
    try {
      const res = await api.syncWatchlistAuction();
      if (res.status === "empty") {
        setFeedback({ text: "预案池为空。请先添加标的，再进行竞价核对。", warning: true });
      } else if (res.status === "not_ready") {
        setFeedback({ text: "预案竞价尚未结束，请在交易日北京时间 09:25 后核对。", warning: true });
      } else if (res.checked === 0) {
        setFeedback({ text: "暂无足够的竞价或竞价时段盘口证据，预案未更新。请查看下方各标的状态。", warning: true });
        await load();
      } else {
        const skipped = res.total - res.checked;
        setFeedback({
          text: `已核对 ${res.checked}/${res.total} 只，${res.volume_ratio_count} 只取得量比。${skipped ? `另有 ${skipped} 只未更新。` : ""}`,
          warning: skipped > 0,
        });
        await load();
        await refreshOverview();
      }
    } catch {
      setFeedback({ text: "竞价核对请求失败，请稍后重试。", warning: true });
    } finally {
      setSyncingAuction(false);
    }
  };

  const handleLookupQuote = async (selectedCode?: string) => {
    const query = (selectedCode ?? form.stock_code).normalize("NFKC").trim();
    if (!query) {
      setOrderError("请输入股票简称或 6 位代码");
      return;
    }
    setLookingUp(true);
    setOrderError(null);
    setSymbolMatches([]);
    try {
      let code = query;
      if (!/^(?:SH|SZ|BJ|[01]\.)?[0-9]{6}(?:\.(?:SH|SZ|BJ))?$/i.test(query)) {
        const { items } = await api.searchQuotes(query);
        const exact = items.filter((item) => item.stock_name === query);
        const matches = exact.length ? exact : items;
        if (matches.length !== 1) {
          setSymbolMatches(matches);
          if (!matches.length) setOrderError("未找到相关 A 股，请核对简称或输入 6 位代码");
          return;
        }
        code = matches[0].stock_code;
      }
      const q = await api.lookupQuote(code);
      setForm((prev) => ({
        ...prev,
        stock_code: q.stock_code,
        stock_name: q.stock_name,
        prev_close: q.prev_close.toFixed(2),
        float_cap_yi: q.float_cap_yi ? String(q.float_cap_yi) : "",
      }));
    } catch (error) {
      const detail = (error as { detail?: unknown }).detail;
      setOrderError(typeof detail === "string" ? detail : "行情请求失败，请稍后重试");
    } finally {
      setLookingUp(false);
    }
  };

  const handleAddSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const code = form.stock_code.normalize("NFKC").trim();
    if (!/^[0-9]{6}$/.test(code)) {
      setOrderError("请先搜索并选择标的，或直接输入完整 6 位代码");
      return;
    }
    setSubmitting(true);
    setOrderError(null);
    try {
      await api.addWatchlist({
        stock_code: code,
        stock_name: form.stock_name,
        sector: form.sector,
        board_position: form.board_position,
        prev_close: Number(form.prev_close),
        float_cap_yi: Number(form.float_cap_yi),
        trigger_mode: form.trigger_mode,
        reason_tag: form.reason_tag || undefined,
      });
      setShowAddModal(false);
      setFeedback({ text: code + " 已在当日预案中。" });
      setForm({
        stock_code: "",
        stock_name: "",
        sector: "",
        board_position: "首板",
        prev_close: "",
        float_cap_yi: "",
        trigger_mode: "MODE_B_SEAL",
        reason_tag: "",
      });
      await load();
      await refreshOverview();
    } catch (err: unknown) {
      const e2 = err as { detail?: string };
      setOrderError(typeof e2.detail === "string" ? e2.detail : "添加预案失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirmOrder = async (forceOverride = false) => {
    if (!orderTarget?.live || !eligible(orderTarget)) return;
    const shares = Number(orderShares);
    if (!Number.isInteger(shares) || shares < 100 || shares % 100) {
      setOrderError("请填写 100 的整数倍股数"); return;
    }
    setSubmitting(true);
    setOrderError(null);
    try {
      await api.openPosition({
        stock_code: orderTarget.stock_code,
        stock_name: orderTarget.stock_name,
        buy_price: orderTarget.live.current_price,
        shares,
        prev_close: orderTarget.prev_close,
        was_sealed_yesterday: true,
        board_position: orderTarget.board_position,
        trigger_mode: orderTarget.trigger_mode,
        force_override: forceOverride,
      });
      setOrderTarget(null);
      invalidate("/api/positions");
      setFeedback({
        text: `已记录持仓 ${orderTarget.stock_name}（${shares} 股 @ ¥${orderTarget.live.current_price.toFixed(2)}）`,
        recorded: true, planId: orderTarget.id,
      });
      await refreshOverview();
    } catch (err: unknown) {
      const e2 = err as { detail?: { message?: string } | string };
      const msg =
        typeof e2.detail === "object" && e2.detail?.message
          ? e2.detail.message
          : typeof e2.detail === "string"
            ? e2.detail
            : "风控拦截：超出允许仓位上限";
      setOrderError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const previewLimitUp = form.prev_close
    ? (Math.round(Number(form.prev_close) * 1.1 * 100) / 100).toFixed(2)
    : "—";

  const capital = overview?.account?.capital ?? 0;
  const estOrderValue = orderTarget?.live ? orderTarget.live.current_price * (Number(orderShares) || 0) : 0;
  const estOrderPct = capital > 0 ? (estOrderValue / capital) * 100 : 0;
  const allowedCap = data?.effective_single_cap ?? 0;
  const watchlistCodes = new Set(data?.items.map((item) => item.stock_code));
  const pendingCodes = new Set(pendingCandidates);
  const batchBusy = candidateBatchId !== null || pendingCandidates.length > 0;
  const availableCodes = (candidates?.items ?? [])
    .filter((item) => !item.in_watchlist && !watchlistCodes.has(item.stock_code) && !pendingCodes.has(item.stock_code))
    .map((item) => item.stock_code);
  const selectedCodes = availableCodes.filter((code) => selectedCandidates.includes(code));
  const allSelected = availableCodes.length > 0 && selectedCodes.length === availableCodes.length;

  return (
    <div className="short-work plan-pane">
      <Heading title="预案与指令" subtitle={data?.trade_date ?
        <>目标交易日 <time dateTime={data.trade_date}>{data.trade_date}</time></> : "等待交易日历核验"}>
        <div className="plan-actions">
          <button
            id="btn-sync-auction"
            type="button"
            disabled={!writable || syncingAuction || !data?.auction_ready}
            onClick={handleSyncAuction}
            className="button"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncingAuction ? "animate-spin" : ""}`} />
            <span>{syncingAuction ? "核对中…" : "09:25 竞价核对"}</span>
          </button>
          <button
            id="btn-add-watchlist" disabled={!writable}
            type="button"
            onClick={() => {
              setOrderError(null);
              setSymbolMatches([]);
              setShowAddModal(true);
            }}
            className="button primary" aria-haspopup="dialog"
          >
            <Plus className="w-4 h-4" /> 添加预案标的
          </button>
        </div>
      </Heading>

      {error && <div className="warning" role="alert">{error}<button className="text-btn" onClick={load}>重新获取</button></div>}
      {feedback && !data?.items.some(item => item.id === feedback.planId) && <PlanFeedback message={feedback} />}

      {data ? <PlanStatus data={data} writable={!!writable} canRecord={!!canRecord} ready={ready} marketBlocked={marketBlocked} /> :
        !error && <p className="panel muted" role="status">正在核对目标交易日、预案和风控状态…</p>}

      <section aria-labelledby="candidate-heading" className="panel plan-candidates">
        <div className="row-between wrap">
          <h2 id="candidate-heading">连板候选
            {candidates && <small> {candidates.items.length} 只</small>}
          </h2>
          <button
            type="button"
            disabled={candidatesLoading}
            onClick={() => {
              setCandidatesLoading(true);
              void loadCandidates();
            }}
            className="text-btn"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${candidatesLoading ? "animate-spin" : ""}`} />
            刷新候选
          </button>
        </div>
        {candidates?.trade_date && (
          <p className="footnote candidate-source">
            <span>行情日期 {candidates.trade_date}</span>
            {candidates.updated_at && <span>更新 {candidates.updated_at}</span>}
            {candidates.source && <span>{candidates.source}</span>}
          </p>
        )}
        {candidatesError && <p role="status" className="mt-3 text-xs text-amber-800">
          暂时无法获取候选，{candidates?.items.length ? "下方保留上次结果。" : ""}请刷新后重试。
        </p>}
        {(batchBusy || batchFeedback) && (
          <div role="status" className="mt-3 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">
            <p>{batchFeedback?.text ?? (candidateBatchId ? "后台正在核验并加入预案…" : "正在提交候选…")}</p>
            {batchFeedback?.joined && !!data?.items.length && <a href="#selected-plans" className="text-btn">查看当日预案<ArrowDown aria-hidden /></a>}
            {batchFeedback?.errors && Object.keys(batchFeedback.errors).length > 0 && (
              <ul className="mt-1 space-y-1 text-amber-800">
                {Object.entries(batchFeedback.errors).map(([code, error]) => (
                  <li key={code}><span className="font-num">{code}</span> {error}</li>
                ))}
              </ul>
            )}
          </div>
        )}
        {!!candidates?.items.length && (
          <div className="short-actions candidate-batch">
            <button
              type="button"
              disabled={!writable || !availableCodes.length}
              onClick={() => setSelectedCandidates(allSelected ? [] : availableCodes)}
              className="button" aria-pressed={allSelected}
            >
              {allSelected ? "取消全选" : "全选未加入"}
            </button>
            <button
              type="button"
              disabled={!writable || batchBusy || !selectedCodes.length}
              onClick={() => void handleAddCandidates(selectedCodes)}
              className={selectedCodes.length ? "button primary" : "button"}
            >
              {batchBusy ? "处理中…" : "批量加入" + (selectedCodes.length ? `（${selectedCodes.length}）` : "")}
            </button>
          </div>
        )}
        {candidates?.items.length ? (
          <ul className="candidate-list" aria-busy={batchBusy}>
            {candidates.items.map((item) => {
              const inWatchlist = item.in_watchlist || watchlistCodes.has(item.stock_code);
              const isPending = pendingCodes.has(item.stock_code);
              return (
                <li key={item.stock_code} data-selected={!inWatchlist && selectedCandidates.includes(item.stock_code)}>
                  <label>
                    <input
                      type="checkbox"
                      aria-label={`选择 ${item.stock_name} ${item.stock_code}`}
                      checked={!inWatchlist && selectedCandidates.includes(item.stock_code)}
                      disabled={!writable || inWatchlist || isPending}
                      onChange={(event) => {
                        const checked = event.currentTarget.checked;
                        setSelectedCandidates((previous) => checked
                          ? [...previous, item.stock_code]
                          : previous.filter((code) => code !== item.stock_code));
                      }}
                      className="shrink-0"
                    />
                    <span id={"candidate-" + item.stock_code}>
                      <strong>{item.stock_name}</strong>
                      <span className="muted">{item.stock_code}</span>
                      <span className="candidate-sector">
                        {item.streak > 1 ? item.streak + " 连板" : "首板"}
                        {item.sector ? " · " + item.sector : ""}
                      </span>
                    </span>
                  </label>
                  <button
                    type="button"
                    disabled={!writable || inWatchlist || batchBusy}
                    onClick={() => void handleAddCandidates([item.stock_code])}
                    className="button" aria-describedby={"candidate-" + item.stock_code}
                  >
                    {inWatchlist ? <><CheckCircle2 aria-hidden />已加入</> : isPending ? "处理中…" : "加入预案"}
                  </button>
                </li>
              );
            })}
          </ul>
        ) : !candidatesError && (
          <p className="muted mt-3" role="status">{candidatesLoading ? "正在加载连板候选…" : "当前快照没有可显示的连板候选。"}</p>
        )}
      </section>

      {data && data.items.length > 0 && (
        <section id="selected-plans" className="stack" aria-label="当日预案明细">
          <div className="row-between wrap plan-summary">
            <h2>预案明细<small>{data.items.length} 只</small></h2>
            <a className="text-btn" href="#candidate-heading">返回候选列表</a>
          </div>
          {data.items.map((item) => {
            const removal = removals[item.id];
            const removing = removal === true;
            const warning = typeof removal === "string" && <PlanFeedback message={{ text: removal, warning: true }} />;
            if (!item.live) return <article key={item.id} id={"plan-" + item.id} tabIndex={-1} className="panel plan-item">
              <div className="row-between">
                <strong>{item.stock_name} · {item.stock_code}</strong>
                {writable && <button type="button" className="text-btn" disabled={removing} aria-busy={removing}
                  onClick={() => handleDelete(item)}>{removing ? "移出中…" : "移出预案"}</button>}
              </div>
              {warning}
              {feedback?.planId === item.id && <PlanFeedback message={feedback} />}
              <AuctionLine item={item} ready={data.auction_ready} />
              {item.auction_status !== "VALID" && item.auction_status !== "PENDING" && item.auction_note && <p className="muted">{item.auction_note}</p>}
              <p className="footnote">暂无有效盘口，暂停信号。最近收盘 {fmtNumber(item.prev_close)} · 预案涨停价 {fmtNumber(item.limit_up_price)}</p>
              {item.risk_announcements.map(a => <a key={a.id} href={a.origin_url} target="_blank" rel="noreferrer" className="warning">{a.title}<ExternalLink /></a>)}
            </article>;
            const st = item.live.status;
            const isP0Blocked = blockedState === "p0_veto" || (!blockedState && st === "P0_BLOCKED");
            const blockedText = blockedState ? entryLabels[blockedState] :
              st === "DATA_BLOCKED" ? entryLabels.data_missing : st === "CAP_BLOCKED" ? entryLabels.cap_zero : null;
            const isReverseVeto = st === "REVERSE_VETO";
            const isExcluded =
              item.auction_status === "EXCLUDED_ONE_WORD" || item.auction_status === "EXCLUDED_LOW_OPEN";
            const isAuctionPending = item.auction_status === "PENDING";
            const canTrigger = !removing && eligible(item);
            const progressToLimit = Math.min(
              100,
              Math.max(0, ((item.live.pct_change + 10) / (item.exact_limit_up_pct + 10)) * 100)
            );

            return (
              <article
                key={item.id}
                id={"plan-" + item.id} tabIndex={-1}
                className="panel plan-item"
              >
                <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3.5 sm:gap-4">
                  {/* Left: Stock identity & Exact Limit-Up Price */}
                  <div className="space-y-2 flex-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                      <span className="plan-name">
                        {item.stock_name}
                      </span>
                      <span className="font-num text-xs font-medium text-slate-500">{item.stock_code}</span>
                      <span className="px-2 py-0.5 rounded-md bg-slate-100 text-slate-700 short-note font-semibold">
                        {item.sector}
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-red-50 text-red-700 short-note font-bold">
                        {item.board_position}
                      </span>

                      {item.live.stale && <span className="text-xs text-amber-800">报价已过期 · {fmtAlertTime(item.live.quote_time)}</span>}
                      {st === "P2_TRIGGER" && !isP0Blocked && !isAuctionPending && (
                        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-red-600 text-white short-note font-bold shadow-xs">
                          <Zap className="w-3 h-3" /> P2 出手确认
                        </span>
                      )}
                      {st === "P3_PREPARE" && !isP0Blocked && !isAuctionPending && (
                        <span className="px-2.5 py-0.5 rounded-full bg-amber-100 text-amber-800 border border-amber-200 short-note font-bold">
                          P3 准备预警
                        </span>
                      )}
                      {isP0Blocked && (
                        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-red-100 text-red-800 border border-red-200 short-note font-bold">
                          <AlertOctagon className="w-3 h-3" /> P0 大盘否决屏蔽
                        </span>
                      )}
                      {!isP0Blocked && blockedText && <span className="short-note text-amber-800">{blockedText}</span>}
                      {isReverseVeto && (
                        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-slate-900 text-white short-note font-bold">
                          <ShieldBan className="w-3 h-3" /> 个股反向否决
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1 text-xs text-slate-600">
                      <span>
                        昨收 <strong className="font-num text-slate-900">{item.prev_close.toFixed(2)}</strong>
                      </span>
                      <span>
                        精确涨停价{" "}
                        <strong className="font-num text-red-600">{item.limit_up_price.toFixed(2)}</strong>
                        <span className="font-num short-note text-slate-600 ml-1">
                          (+{item.exact_limit_up_pct.toFixed(2)}%)
                        </span>
                      </span>
                      <AuctionLine item={item} ready={data.auction_ready} />
                    </div>

                    {item.reason_tag && (
                      <div className="text-xs text-slate-500">
                        催化逻辑：{item.reason_tag}（{item.reason_source || "东方财富概念"}）
                      </div>
                    )}

                    {/* Limit-up proximity bar */}
                    <div className="pt-0.5 max-w-md">
                      <div className="flex justify-between short-note text-slate-600 mb-1">
                        <span>冲击涨停进度</span>
                        <span className="font-num">距涨停 {item.live.dist_to_lu_pct.toFixed(2)}%</span>
                      </div>
                      <div className="h-1.5 w-full rounded-full bg-slate-100 overflow-hidden">
                        <div
                          className={`h-full rounded-full transition-all duration-300 ${
                            item.live.dist_to_lu_pct <= 0.05 ? "bg-red-600" : "bg-amber-500"
                          }`}
                          style={{ width: `${progressToLimit}%` }}
                        />
                      </div>
                    </div>
                  </div>

                  {/* Right: Live Price + Segmented Mode Toggle + Action Button */}
                  <div className="flex items-center justify-between sm:justify-end gap-4 shrink-0 pt-2 sm:pt-0 border-t sm:border-t-0 border-slate-100">
                    <div className="text-left sm:text-right">
                      <div className={`font-num plan-price ${pctColorClass(item.live.pct_change)}`}>
                        {item.live.current_price.toFixed(2)}
                      </div>
                      <div className={`font-num text-xs font-bold ${pctColorClass(item.live.pct_change)}`}>
                        {fmtSignedPct(item.live.pct_change)}
                      </div>
                    </div>

                    <div className="flex flex-col items-end gap-2">
                      <button
                        type="button"
                        disabled={!canTrigger}
                        onClick={() => {
                          setOrderError(null);
                          setOrderTarget(item.id);
                        }}
                        aria-haspopup="dialog"
                        className={canTrigger ? "button primary" : "button"}
                      >
                        {canTrigger ? "记录持仓" : !canRecord ? "只读" : item.live.stale ? "暂停信号" :
                          isAuctionPending ? "待竞价核对" : isP0Blocked ? "P0 已锁定" : blockedText ? "暂停信号" : isReverseVeto ? "已否决" :
                          isExcluded ? "竞价未通过" : !item.is_active ? "预案未启用" : "暂停信号"}
                      </button>

                      <div className="flex items-center gap-1.5">
                        <fieldset disabled={!writable || removing}>
                          <Segments label={item.stock_name + "触发模式"} value={item.trigger_mode} items={triggerModes}
                            set={mode => void handleToggleMode(item, mode)} />
                        </fieldset>
                        <button
                          type="button"
                          disabled={!writable || removing} onClick={() => handleDelete(item)}
                          className="icon-btn" aria-busy={removing}
                          title={removing ? "移出中…" : "移出预案池"}
                        >
                          {removing ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
                        </button>
                      </div>
                    </div>
                  </div>
                </div>

                {warning}
                {feedback?.planId === item.id && <div className="mt-3"><PlanFeedback message={feedback} /></div>}
                {/* Warnings: Auction Note / Reverse Veto / Announcement Risks */}
                {((!isAuctionPending && item.auction_note) || item.live.reverse_veto_reason || item.risk_announcements.length > 0) && (
                  <div className="mt-3 space-y-1.5">
                    {item.live.reverse_veto_reason && (
                      <div className="flex items-center gap-2 text-xs text-red-800 bg-red-50/90 border border-red-200/80 rounded-xl px-3 py-2 font-medium">
                        <ShieldBan className="w-3.5 h-3.5 shrink-0 text-red-600" />
                        <span>反向一票否决：{item.live.reverse_veto_reason}</span>
                      </div>
                    )}
                    {!isAuctionPending && item.auction_status !== "VALID" && item.auction_note && (
                      <div className="flex items-center gap-2 text-xs text-amber-900 bg-amber-50/90 border border-amber-200/80 rounded-xl px-3 py-2">
                        <AlertTriangle className="w-3.5 h-3.5 shrink-0 text-amber-600" />
                        <span>09:25 竞价核对：{item.auction_note}</span>
                      </div>
                    )}
                    {item.risk_announcements.map((ann) => (
                      <div
                        key={ann.id}
                        className="flex flex-wrap items-center justify-between gap-2 text-xs text-red-900 bg-red-50/75 border border-red-200/75 rounded-xl px-3 py-2"
                      >
                        <div className="flex items-center gap-2">
                          <span className="px-1.5 py-0.5 rounded bg-red-600 text-white short-note font-bold">
                            公告排雷
                          </span>
                          <span className="font-semibold">{ann.title}</span>
                        </div>
                        <a
                          href={ann.origin_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 short-note font-semibold text-red-700 hover:underline shrink-0"
                        >
                          来源：{ann.source_name} · {fmtTimeShort(ann.published_at)}
                          <ExternalLink className="w-3 h-3" />
                        </a>
                      </div>
                    ))}
                  </div>
                )}

                {/* Orderbook & Rule Metrics Strip */}
                <div className="mt-3.5 pt-3 border-t border-slate-100 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 sm:gap-2.5 text-xs">
                  <div className="metric-well px-3 py-2">
                    <div className="short-note font-medium text-slate-600">封单金额 / 时长</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {item.live.seal_amount_wan > 0
                        ? `${Math.round(item.live.seal_amount_wan).toLocaleString()}万 · ${item.live.sealed_seconds}s`
                        : "未封板"}
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="short-note font-medium text-slate-600">卖一余量 / 3s衰减</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {Math.round(item.live.ask1_amount_wan)}万 · {item.live.ask1_decay_3s_pct.toFixed(0)}%
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="short-note font-medium text-slate-600">卖一至卖五总额</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {Math.round(item.live.ask1_to_5_total_wan).toLocaleString()}万
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="short-note font-medium text-slate-600">分时均线乖离</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {fmtSignedPct(item.live.vwap_bias_pct)}
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="short-note font-medium text-slate-600">换手率（&gt;35%否决）</div>
                    <div
                      className={`font-num font-bold mt-0.5 ${
                        item.live.turnover_pct > 35 ? "text-red-600" : "text-slate-900"
                      }`}
                    >
                      {fmtNumber(item.live.turnover_pct, 1, "%")}
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="short-note font-medium text-slate-600">炸板次数（&gt;2次否决）</div>
                    <div
                      className={`font-num font-bold mt-0.5 ${
                        item.live.broken_count > 2 ? "text-red-600" : "text-slate-900"
                      }`}
                    >
                      {item.live.broken_count} 次
                    </div>
                  </div>
                </div>

                {/* Expandable Local Canvas K-line / Intraday + 5-Level Orderbook Depth */}
                <div className="mt-3">
                  <button
                    type="button"
                    onClick={() =>
                      setExpandedL5((prev) => ({ ...prev, [item.id]: !prev[item.id] }))
                    }
                    className="text-btn plan-chart-button" aria-expanded={!!expandedL5[item.id]}
                  >
                    <ChevronDown
                      className={`w-3.5 h-3.5 transition-transform ${
                        expandedL5[item.id] ? "rotate-180" : ""
                      }`}
                    />
                    <span>
                      {expandedL5[item.id] ? "收起分时/日K与五档盘口" : "展开分时/日K走势与五档盘口"}
                      {item.live.orderbook_source ? `（${item.live.orderbook_source}）` : ""}
                    </span>
                  </button>
                  {expandedL5[item.id] && (
                    <div className="mt-3 pt-3 border-t border-slate-100 grid grid-cols-1 xl:grid-cols-12 gap-4">
                      <div className="xl:col-span-7">
                        <LocalKlineChart
                          code={item.stock_code}
                          title={`${item.stock_name}（${item.stock_code}）`}
                          isIndex={false}
                          scenarioKey={overview?.scenario || ""}
                          observedAt={overview?.observed_at}
                          marketDay={overview?.trade_date}
                          defaultPeriod="intraday"
                          height={210}
                          limitUpPrice={item.limit_up_price}
                        />
                      </div>
                      <div className="xl:col-span-5">
                        <OrderbookDepth
                          bids={item.live.bids}
                          asks={item.live.asks}
                          source={item.live.orderbook_source}
                          quoteTime={item.live.quote_time}
                        />
                      </div>
                    </div>
                  )}
                </div>

              </article>
            );
          })}
        </section>
      )}

      {orderTarget?.live && (
        <Dialog open onOpenChange={open => { if (!open) setOrderTarget(null); }}>
          <DialogContent centered={false} className="panel short-dialog" showCloseButton={false} initialFocus={sharesInput}>
            <div className="row-between">
              <DialogTitle>持仓记账 · {orderTarget.stock_name}</DialogTitle>
              <DialogClose className="icon-btn" aria-label="关闭"><X /></DialogClose>
            </div>
            <DialogDescription className="footnote">按当前价记录已买入的股票，不会下单。</DialogDescription>

            <div className="metric-well p-3.5 text-xs space-y-2">
              <div className="flex justify-between">
                <span className="text-slate-500">精确涨停价 / 当前价</span>
                <span className="font-num font-bold text-red-600">
                  ¥{orderTarget.limit_up_price.toFixed(2)} / ¥{orderTarget.live.current_price.toFixed(2)}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">当前允许单票仓位上限</span>
                <span className="font-num font-bold text-slate-900">≤ {allowedCap}%</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">本次记录仓位占比</span>
                <span
                  className={`font-num font-bold ${
                    estOrderPct > allowedCap ? "text-red-600" : "text-emerald-600"
                  }`}
                >
                  {estOrderPct.toFixed(1)}%（¥{estOrderValue.toLocaleString("zh-CN", { maximumFractionDigits: 0 })}）
                </span>
              </div>
            </div>

            <div>
              <label htmlFor="input-order-shares">
                买入股数（100 股整数倍）
              </label>
              <input
                id="input-order-shares" ref={sharesInput} inputMode="numeric"
                type="number"
                step={100}
                min={100}
                value={orderShares}
                onChange={(e) => setOrderShares(e.target.value)}
                className="short-input"
              />
            </div>

            {estOrderPct > allowedCap && (
              <div className="warning" role="status">
                本次仓位 {estOrderPct.toFixed(1)}% 超出允许上限 {allowedCap}%，系统将默认拦截。
              </div>
            )}

            {orderError && <div className="warning" role="alert">{orderError}</div>}

            <div className="flex items-center justify-end gap-2 pt-2">
              <DialogClose className="button">取消</DialogClose>
              <button
                type="button"
                disabled={submitting || !eligible(orderTarget)}
                onClick={() => handleConfirmOrder(false)}
                className="button primary"
              >
                {submitting ? "校验中..." : !eligible(orderTarget) ? "信号已失效" : "确认录入持仓"}
              </button>
            </div>
          </DialogContent>
        </Dialog>
      )}

      {showAddModal && (
        <Dialog open onOpenChange={setShowAddModal}>
          <DialogContent centered={false} className="panel short-dialog" showCloseButton={false} initialFocus={stockInput}>
            <form onSubmit={handleAddSubmit}>
              <div className="row-between">
                <DialogTitle>添加盘前精选预案</DialogTitle>
                <DialogClose type="button" className="icon-btn" aria-label="关闭"><X /></DialogClose>
              </div>
              <div>
                <label htmlFor="plan-query">股票简称或代码</label>
                <div className="lookup-row">
                  <input
                    id="plan-query" ref={stockInput} className="short-input"
                    required
                    placeholder="如 盛达资源或 000603"
                    value={form.stock_code}
                    disabled={lookingUp}
                    onChange={(e) => {
                      setSymbolMatches([]);
                      setForm({ ...form, stock_code: e.target.value });
                    }}
                    onKeyDown={e => {
                      if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
                      e.preventDefault();
                      void handleLookupQuote();
                    }}
                  />
                  <button type="button" disabled={lookingUp} onClick={() => void handleLookupQuote()} className="button">
                    <Search aria-hidden />
                    {lookingUp ? "查询中…" : "搜索标的"}
                  </button>
                </div>
                {symbolMatches.length > 0 && (
                  <ul className="lookup-matches" aria-label="匹配的股票">
                    {symbolMatches.map((item) => (
                      <li key={item.stock_code}>
                        <button type="button" onClick={() => void handleLookupQuote(item.stock_code)}>
                          {item.stock_name} <span className="muted">{item.stock_code}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                <DialogDescription className="footnote mt-1">
                  搜索后自动填入行情。请核对名称、昨收和流通市值。
                </DialogDescription>
              </div>
              <div className="short-fields">
                <label>
                  股票名称
                  <input className="short-input" required placeholder="如 盛达资源" value={form.stock_name}
                    onChange={(e) => setForm({ ...form, stock_name: e.target.value })} />
                </label>
                <label>
                  流通市值（亿元）
                  <input className="short-input" type="number" inputMode="decimal" step="any" min="0.0001" required
                    value={form.float_cap_yi} onChange={(e) => setForm({ ...form, float_cap_yi: e.target.value })} />
                </label>
                <label>
                  昨日收盘价
                  <input id="plan-prev-close" className="short-input" required type="number" inputMode="decimal"
                    step="0.01" placeholder="14.32" value={form.prev_close}
                    onChange={(e) => setForm({ ...form, prev_close: e.target.value })} />
                </label>
                <label>
                  预估涨停价
                  <output htmlFor="plan-prev-close">¥{previewLimitUp}</output>
                </label>
                <label>
                  主线板块
                  <input className="short-input" value={form.sector}
                    onChange={(e) => setForm({ ...form, sector: e.target.value })} />
                </label>
                <label>
                  板位
                  <select className="short-input" value={form.board_position}
                    onChange={(e) => setForm({ ...form, board_position: e.target.value })}>
                    <option value="首板">首板</option>
                    <option value="1进2">1进2</option>
                    <option value="连板">连板</option>
                  </select>
                </label>
              </div>
              <label>
                触发模式
                <select className="short-input" value={form.trigger_mode}
                  onChange={(e) => setForm({ ...form, trigger_mode: e.target.value })}>
                  <option value="MODE_B_SEAL">模式 B · 封板或回封（默认）</option>
                  <option value="MODE_A_SWEEP">模式 A · 扫板（高弹性）</option>
                </select>
              </label>
              <label>
                涨停/入选逻辑
                <input className="short-input" placeholder="主线共振+换手充分" value={form.reason_tag}
                  onChange={(e) => setForm({ ...form, reason_tag: e.target.value })} />
              </label>
              {orderError && <div className="warning" role="alert">{orderError}</div>}
              <div className="flex justify-end gap-2">
                <DialogClose type="button" className="button">取消</DialogClose>
                <button type="submit" disabled={submitting || lookingUp} className="button primary">
                  {submitting ? "保存中…" : "保存预案"}
                </button>
              </div>
            </form>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
