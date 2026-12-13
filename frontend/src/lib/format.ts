/**
 * 缺数渲染规范（PRD 10.2 & Tech Design 3.2）:
 * 严格区分 0 与 null/undefined；接口失败或字段为 null 时统一展示「—（获取失败）」，严禁渲染为 0。
 */

export const MISSING_TEXT = "—（获取失败）";

export function isMissing(val: unknown): val is null | undefined {
  return val === null || val === undefined || (typeof val === "number" && Number.isNaN(val));
}

export function fmtNumber(val: number | null | undefined, digits = 2, suffix = ""): string {
  if (isMissing(val)) return MISSING_TEXT;
  return `${val.toFixed(digits)}${suffix}`;
}

export function fmtSignedPct(val: number | null | undefined, digits = 2): string {
  if (isMissing(val)) return MISSING_TEXT;
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toFixed(digits)}%`;
}

export function fmtInt(val: number | null | undefined, suffix = ""): string {
  if (isMissing(val)) return MISSING_TEXT;
  return `${Math.round(val).toLocaleString("zh-CN")}${suffix}`;
}

export function fmtCurrency(val: number | null | undefined, showSign = false): string {
  if (isMissing(val)) return MISSING_TEXT;
  const sign = showSign && val > 0 ? "+" : "";
  return `${sign}¥${val.toLocaleString("zh-CN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

export function fmtTimeShort(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString("zh-CN", { timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hour12: false });
  } catch {
    return iso.slice(11, 16);
  }
}

const alertTimeFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function fmtAlertTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  // Legacy alert responses omitted the UTC offset from database timestamps.
  const date = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : `${iso}Z`);
  return Number.isNaN(date.getTime()) ? "—" : alertTimeFormat.format(date);
}

export function pctColorClass(val: number | null | undefined): string {
  if (isMissing(val)) return "text-slate-400";
  if (val > 0) return "text-red-600";
  if (val < 0) return "text-emerald-600";
  return "text-slate-600";
}
