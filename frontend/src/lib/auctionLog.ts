// These are per-day counts, not a per-account event stream. Never render raw API responses.
export const counters = {
  no_scope: "无可调度工作区", no_pending: "无待核对预案", calendar_skip: "日期不符", scan_error: "扫描失败",
  dispatches: "进入取价调度", queued: "新排队", cached: "命中缓存", joined: "合并请求", backoff: "等待重试",
  batches: "排队批次", finished: "已完成", skipped: "已跳过", cancelled: "已取消", error: "批次异常",
  attempted: "处理条数", new_quotes: "新写入价格", reused_book: "复用已有盘口", fresh_quotes: "定时新取价",
  fresh_ready: "新取价且证据完整", ready: "全部证据完整", needs_book: "缺竞价盘口", empty: "暂无数据", failed: "取价失败",
} as const;
export type Counts = Record<keyof typeof counters, number>;
export type LogDay = { date: string; observed: number; counts?: Counts };
export type LogSummary = { today: string; days: LogDay[] };

function validDate(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const t = Date.parse(value);
  return Number.isFinite(t) && new Date(t).toISOString().slice(0, 10) === value;
}

// UTC arithmetic on calendar labels only. The backend supplies the Shanghai day.
export function week(today: string): string[] {
  return Array.from({ length: 7 }, (_, n) =>
    new Date(Date.parse(today) - (6 - n) * 86400000).toISOString().slice(0, 10));
}

const record = (v: unknown): v is Record<string, unknown> => typeof v === "object" && !!v && !Array.isArray(v);
const quantity = (n: unknown): n is number => Number.isSafeInteger(n) && Number(n) >= 0;

export function parseLog(body: unknown, operator: boolean): LogSummary | null {
  if (!record(body) || body.timezone !== "Asia/Shanghai" || body.source !== "scheduled" ||
    body.slots_per_window !== 15 || !validDate(body.today) || !Array.isArray(body.days) || body.days.length > 7) return null;
  const remaining = new Set(week(body.today));
  const days: LogDay[] = [];
  for (const row of body.days) {
    if (!record(row) || !validDate(row.date) || !remaining.delete(row.date) ||
      !quantity(row.observed_slots) || row.observed_slots > 15 || (!operator && row.observed_slots === 0)) return null;
    const day: LogDay = { date: row.date, observed: row.observed_slots };
    if (operator) {
      const values = {} as Counts;
      for (const key of Object.keys(counters) as (keyof Counts)[]) {
        const value = row[key];
        if (!quantity(value)) return null;
        values[key] = value;
      }
      if (values.fresh_quotes !== values.new_quotes - values.reused_book ||
        values.fresh_ready > Math.min(values.fresh_quotes, values.ready) ||
        values.new_quotes > values.attempted || (!values.finished && values.attempted)) return null;
      day.counts = values;
    }
    days.push(day);
  }
  return { today: body.today, days };
}

export type LogResult = LogSummary | "locked" | "invalid" | "unavailable" | "insecure";

export async function readLog(signal: AbortSignal, key?: string): Promise<LogResult> {
  const operator = key !== undefined;
  if (operator) {
    if (!/^[A-Za-z0-9_-]{43,128}$/.test(key)) return "invalid";
    if (!window.isSecureContext) return "insecure";
  }
  try {
    // No application API cache, workspace cookie, redirection, URL key, or automatic retries.
    const response = await fetch(operator ? "/api/ops/auction" : "/api/health/auction", {
      cache: "no-store", mode: "same-origin", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
      signal, headers: operator ? { Authorization: "Bearer " + key } : {},
    });
    if (operator && response.status === 403) return "locked";
    if (!response.ok) return "unavailable";
    return parseLog(await response.json(), operator) ?? "unavailable";
  } catch {
    return "unavailable";
  }
}

export function diagnosis(c: Counts): string {
  if (c.fresh_quotes) return `新取到 ${c.fresh_quotes} 条竞价价格，其中 ${c.fresh_ready} 条当批证据完整。`;
  if (c.batches > c.finished + c.skipped + c.cancelled + c.error)
    return "有批次尚无结果，可能仍在处理或记录不全。请稍后再查。";
  if (c.scan_error || c.error || c.failed) return "未确认定时新取价。扫描、批次或取价过程有异常。";
  if (c.reused_book || c.cached || c.joined) return "有复用或合并请求，未确认定时任务新取得价格。";
  if (!c.dispatches && (c.no_scope || c.no_pending)) return "没有符合条件的待核对目标，未进入取价调度。";
  if (!c.dispatches && c.calendar_skip) return "交易日历与目标日期不符，已跳过。";
  return "本日暂无定时新取价的证据。";
}
