import type { MarketOverview, NewsEventItem } from "./types";

export interface Session {
  user: string;
  account: string;
  actions: ("write" | "subscribe" | "record")[];
  strategies: ("short" | "long")[];
  public_market: boolean;
  configured: boolean;
  browser_workspace?: boolean;
  external_push: boolean;
  home?: {
    market: MarketOverview;
    headlines?: Pick<NewsEventItem, "id" | "source_name" | "published_at" | "title" | "important">[];
    sources: News["sources"];
    funds?: Pick<Etfs, "date" | "slot" | "previous_date" | "error" | "stale" | "covered" | "groups" | "anchor"> &
      {total: number; row: Fund};
  };
}

export type Point = [string, number];
export interface FundSample {
  slot: string;
  timestamp: string;
  source: string;
  amount: number;
  base: number | null;
  base_timestamp: string | null;
  base_source: string | null;
}
export interface Fund {
  samples?: FundSample[];
  thscode: string;
  name: string;
  group: string;
  family?: string;
  benchmark_code?: string;
  profile_name?: string;
  sampled: boolean;
  research?: boolean;
  supplement?: boolean;
  cross_border?: boolean;
  amount: number | null;
  pct: number | null;
  price: number | null;
  base: number | null;
  base_source?: string | null;
  base_timestamp?: string | null;
  ratio: number | null;
  source: string | null;
  retirement?: { halted: string; liquidation: string; source: string; url: string };
  last_date?: string | null;
  timestamp?: string;
}
export interface Group {
  name: string;
  count: number;
  covered: number;
  paired: number;
  amount: number | null;
  pct: number | null;
  base: number | null;
  compared: number | null;
  ratio: number | null;
}
export interface FundChart {
  thscode: string;
  name: string;
  source: string | null;
  points: Point[];
  turnover?: { source: string; day: string; previous: string; times: string[]; latest: number[]; prior: number[] };
}
export interface EtfDisclosure {
  basis?: { day: string; close: number; nav: number; gap_pct: number; source?: string };
  attempt?: string;
  checked?: string;
  nav_attempt?: string;
  nav_checked?: string;
  notices?: Array<{ id: string; title: string; url: string; date: string; tags: string[] }>;
}
export type FundProfile = {
  name: string; target: string; group: string; management: number; custody: number;
  assets_yi: number; size_date: string; as_of?: string;
};
export interface Etfs {
  profiles?: { as_of: string; items: Record<string, FundProfile> };
  disclosures?: Record<string, EtfDisclosure>;
  chart_version?: string | null;
  catalog_date: string;
  date: string;
  previous_date: string;
  slot: string;
  updated_at: string;
  stale: boolean;
  refreshing: boolean;
  error: string | null;
  anchor: FundChart;
  groups: Group[];
  items: Fund[];
  covered: number;
  retired: number;
  turnover_as_of?: string | null;
  turnover_count: number;
  calendar: string;
}
export type EtfWatch = { symbol: string; move_pct: number; volume_ratio: number };

export type News = {
  items: NewsEventItem[];
  sources: Record<string, {
    ok: boolean; checked_at: string; last_success?: string | null; latest?: string; stale?: boolean;
    first_check?: string; threshold_s?: number; recovered_at?: string; gap_since?: string;
  }>;
};
export type Rule = "balanced" | "trend" | "momentum" | "defensive" | "hive" | "benchmark";
export type Period = "validation" | "full" | "development" | "early" | "since2017";
export interface Contribution {
  start_close: string;
  end: string;
  initial: number;
  net: number;
  return_pct: number;
  cash_pct: number;
  rows: Array<{
    symbol: string; price_pnl: number; dividends: number; cost: number; net: number;
    points: number; weight_pct: number;
  }>;
}
export interface Result {
  id: Rule;
  label: string;
  start: string;
  end: string;
  sessions: number;
  annual_pct: number;
  return_pct: number;
  drawdown_pct: number;
  drawdown_peak: string;
  drawdown_bottom: string;
  recovered: string | null;
  high_day: string;
  current_drawdown_pct: number;
  underwater_days: number;
  volatility_pct: number;
  sharpe: number | null;
  yearly: Record<string, number>;
  attribution?: Record<string, Contribution>;
  ending_value: number;
  dividends: number;
  commission: number;
  slippage: number;
  trades: number;
  curve: Point[];
  stress_annual_pct: number;
  rolling_wins: number;
  rolling_count: number;
  rolling_worst_pct: number;
  cash: number;
  positions: Record<string, number>;
  executions: Array<{
    date: string;
    signal: string;
    targets: Record<string, number>;
    trades: Array<{ symbol: string; units: number; open: number; fill: number; commission: number }>;
    cash: number;
  }>;
}
type Observed = Pick<Result, "label" | "start" | "end" | "return_pct" | "drawdown_pct" | "trades" | "ending_value"> &
  { annual_pct: number | null };
export interface Registration {
  registered_at: string;
  base_date: string;
  base_hash: string;
  definition: string;
  not_before: string;
  through: string;
  sessions: number;
  runs: Partial<Record<Rule, Observed>>;
}
export type HoldingMonths = "12" | "24" | "36";
export interface EntryWindow {
  start: string;
  end: string;
  days: number;
  runs: Record<Rule, Pick<Result, "return_pct" | "drawdown_pct">>;
}
export interface PlanSnapshot {
  signal: string;
  session: string;
  recorded_at: string;
  definition: string;
  data_hash: string;
  previous: string;
  hash: string;
  weights: Record<Rule, Record<string, number>>;
}
export interface OpeningCheck {
  session: string;
  target_hash: string;
  observed_at: string;
  hash: string;
  quotes: Record<string, { fuyao: number; tencent: number; fuyao_at: string; tencent_at: string }>;
}
export interface Allocation {
  max_loss: number;
  train_years: number;
  base: string;
  rolling: string;
  choices: Array<{
    year: number; start: string; end: string; chosen: string; qualified: number;
    candidates: Record<string, {annual_pct: number; drawdown_pct: number}>;
  }>;
  periods: Record<string, {start: string; end: string; runs: Record<string, {
    annual_pct: number | null; drawdown_pct: number; return_pct: number; stress_annual_pct: number | null;
    yearly: Record<string, number>; trades: number; ending_value: number; volatility_pct: number; traded_amount: number;
  }>}>;
}
type MarketStudyRun = Pick<Result, "annual_pct" | "drawdown_pct" | "return_pct" | "commission" | "slippage" | "ending_value" | "trades"> & {
  ytd_pct: number | null; max_participation_day: string | null; max_participation_pct: number | null; blocked_units: number;
};

type ReplicationRun = Omit<MarketStudyRun, "blocked_units"> & {
  blocked: Array<{ date: string; units: number }>;
  mark_units: number; mark_gap: number; mark_gap_pct: number;
  mark_annual_pct: number; unit_annual_pct: number;
};

export interface Replication {
  through: string; mark: string; protocol: string; archive_hash: string;
  passed: boolean; unit_check: boolean;
  funds: Record<string, {
    name: string; bars: number; first_quote: string; missed_auctions: string[]; suspensions: string[];
    basis: NonNullable<EtfDisclosure["basis"]>;
  }>;
  periods: Record<"main" | "later", {
    start: string; sessions: number;
    standard: Record<string, ReplicationRun>; stress: Record<string, ReplicationRun>;
  }>;
}

type ExecutionRun = Omit<MarketStudyRun, "blocked_units" | "max_participation_day" | "max_participation_pct"> & {
  skips: number; skipped_units: number; units: number; halts: number;
};
export interface ExecutionStudy {
  through: string; protocol: string; notices: number; notice_days: number;
  criteria: {delay: boolean; delay_checks: number; delay_met: number; warning: boolean; warning_checks: number;
    warning_met: number; reduced_drawdown: number};
  checks: {books: number; days: number; trades: number; controls: number};
  periods: Record<Period, { start: string; end: string; warnings: number; months: number } &
    Record<"standard" | "stress", Record<"open" | "close", Record<"base" | "cross" | "guard", ExecutionRun>>>>;
}

type CapitalRun = Pick<MarketStudyRun, "annual_pct" | "drawdown_pct" | "return_pct" | "commission" | "slippage" |
  "ending_value" | "trades" | "ytd_pct"> & {
    cash_pct: number; bond_pct: number; no_bonds: number; floor_trades: number; participation_pct: number;
    day: string; fund: string; above_one: number; above_five: number;
  };
type CapitalBook = Record<"monthly" | "quarterly", Record<"base" | "cross", CapitalRun>>;
export interface CapitalStudy {
  through: string; protocol: string; archive_hash: string; principals: number[];
  criteria: {total: number; cost: number; drawdown: number; annual: number; passed: number};
  checks: {books: number; days: number; trades: number; controls: number};
  quality: {bars: number; recent: number};
  periods: Record<Period, {start: string; end: string; sessions: number} &
    Record<"standard" | "stress", Record<string, CapitalBook>>>;
}

export interface Diversification {
  capital?: CapitalStudy;
  execution?: ExecutionStudy;
  replication?: Replication;
  through: string; protocol: string; archive_hash: string; passed: boolean;
  periods: Record<Period, {
    start: string; end: string; sessions: number;
    standard: { base: MarketStudyRun; cross: MarketStudyRun };
    stress: { base: MarketStudyRun; cross: MarketStudyRun };
    entries: Record<string, {
      wins: number; count: number; losses: number; median_points: number; worst_points: number;
      worst_start: string; worst_end: string;
    }>;
  }>;
  basis: {
    latest: string; close: number; unit_value: number; gap_pct: number; value_gap: number;
    full_units: number; matched: number; above_10: number; missing: number; portfolio_pct: number;
  };
  quality: {
    bars: number; different_days: string[]; monthly_warnings: number; month_starts: number;
    recent: number; skip: string; split: string;
  };
  checks: { books: number; days: number; controls: number; trades: number };
}

export interface PairedObservation {
  tencent_days?: string[];
  plan: {
    registered_at: string; signal: string; first: string; close: number; fund: string;
    hash: string; protocol: string; target_hash: string; window: [string, string]; capital: number;
    order: string[]; base: Record<string, number>; cross: Record<string, number>;
  };
  hash: string; through: string; openings: OpeningCheck[]; misses: Record<string, string>; sessions: number;
  runs: Partial<Record<"base" | "cross", Pick<Observed, "annual_pct" | "return_pct" | "drawdown_pct" | "ending_value">>>;
}
export interface Report {
  paired?: PairedObservation | null;
  paired_warning?: string | null;
  diversification?: Diversification | null;
  allocation?: Allocation | null;
  plans?: PlanSnapshot[];
  openings?: OpeningCheck[];
  entries: { windows: Record<HoldingMonths, EntryWindow[]>; omitted: string[] };
  hash: string;
  as_of: string;
  fetched_at: string;
  checked: string[];
  checked_open: string[];
  sina_days?: Record<string,string[]>;
  forward?: Registration | null;
  forward_warning?: string | null;
  prior_registration?: Pick<Registration, "registered_at" | "definition" | "base_hash" | "sessions" | "through">;
  actions: {
    splits: Array<{ symbol: string; date: string; ratio: number; rounding: string; url: string; source: string }>;
    suspensions: Array<{ symbol: string; dates: string[]; url: string; source: string }>;
  };
  missing: Array<{ day: string; symbol: string }>;
  dividend_count: number;
  split_count: number;
  capital: number;
  universe: Record<string, string>;
  periods: Record<Period, {
    runs: Record<Rule, Result>;
    stress: { lookback: number; cost_bp: number; annual_pct: number; drawdown_pct: number }[];
    no_gold_annual_pct: number;
    no_gold_drawdown_pct: number;
  }>;
}
export interface Research { report: Report | null; expected_date: string | null; error: string | null }

// Reuse ICU formatters while repainting an entire quote book or switching strategies.
const priceFormats = new Map<number, Intl.NumberFormat>();
export function number(value: number | null | undefined, digits = 2) {
  if (value == null || !Number.isFinite(value)) return "—";
  let format = priceFormats.get(digits);
  if (!format) {
    format = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: digits, maximumFractionDigits: digits});
    priceFormats.set(digits, format);
  }
  return format.format(value);
}
export function percent(value: number | null | undefined, digits = 2) {
  return value == null ? "—" : `${value > 0 ? "+" : ""}${number(value, digits)}%`;
}
export function amount(value?: number | null) {
  if (value == null) return "—";
  return value >= 1e8 ? number(value / 1e8) + " 亿" : number(value / 1e4, 1) + " 万";
}
export function direction(value?: number | null) {
  return value == null || !value ? "" : value > 0 ? "positive" : "negative";
}
const clock = {timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hourCycle: "h23"} as const;
const timeFormat = new Intl.DateTimeFormat("zh-CN", clock);
const datedTimeFormat = new Intl.DateTimeFormat("zh-CN", {...clock, month:"2-digit", day:"2-digit"});
export function localTime(iso?: string, withDate = false) {
  return iso ? (withDate ? datedTimeFormat : timeFormat).format(new Date(iso)) : "—";
}
