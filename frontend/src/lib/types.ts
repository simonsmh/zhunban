export interface IndexQuote {
  code: string;
  name: string;
  price: number | null;
  pct_change: number | null;
  change: number | null;
  status: "OK" | "DELAYED" | "MISSING";
}

export interface MarketRisk {
  risk_p0_veto: boolean;
  risk_data_anomaly: boolean;
  veto_reasons: string[];
  cycle_code: "ICE" | "LAUNCH" | "CLIMAX" | "EBB" | "UNKNOWN";
  cycle_label: string;
  total_pos_cap: number;
  single_pos_cap: number;
  strategy_advice: string;
}

export type ShortEntryStatus = "closed" | "p0_veto" | "data_missing" | "cap_zero" | "open";

export interface BreadthSummary {
  provider: "eastmoney" | "xuangubao" | "fuyao";
  day: string;
  observed_at: string | null;
  received_at: string;
  up_count: number;
  down_count: number;
  flat_count: number | null;
  label: string;
  scope: "sh_sz" | "provider_a" | "all_a";
  status: "fresh" | "closed" | "stale" | "unverified" | "wrong_session" | "outside_window" | "display_only";
  clock: "exchange" | "capture" | "corroborated" | "unverified";
}

export interface MarketBreadth {
  date: string;
  close: boolean;
  source: string;
  captured_at: string;
  pages: number;
  checked: string[];
  markets: Record<string, { total:number; up:number; down:number; flat:number; unknown:number; bins:number[] }>;
}

export interface MarketOverview {
  version: string;
  breadth?: MarketBreadth | null;
  breadth_summary?: BreadthSummary | null;
  entry_status?: ShortEntryStatus;
  plan_date?: string | null;
  observed_at: string;
  private_account: boolean;
  trade_date: string;
  updated_at: string;
  freshness_tag: string;
  data_source: string;
  data_source_label: string;
  pools_source?: string | null;
  is_snapshot_delayed: boolean;
  scenario: string;
  indices: IndexQuote[];
  turnover_trillion: number | null;
  emotion_temp: number | null;
  up_count: number | null;
  down_count: number | null;
  flat_count: number | null;
  limit_up_count: number | null;
  limit_down_count: number | null;
  broken_board_count: number | null;
  seal_rate: number | null;
  broken_rate: number | null;
  yesterday_lu_sample?: {
    day: string; source: string; total: number;
    required: number; received: number; oldest: string | null;
  } | null;
  yesterday_lu_avg_pct: number | null;
  yesterday_lu_big_loss_ratio: number | null;
  max_streak: number | null;
  streak_2plus_count: number | null;
  top_sector: string | null;
  top_sector_count: number | null;
  top_sector_source: string;
  big_loss_count: number | null;
  big_loss_definition: string;
  risk: MarketRisk;
  ladder: Array<{
    streak: number;
    stocks: Array<{ code: string; name: string; sector: string }>;
  }>;
  sectors: Array<{
    name: string;
    limit_up_count: number;
    avg_pct: number;
  }>;
  intraday_series: Array<{
    time: number;
    label?: string;
    value: number;
    price?: number;
    vwap?: number;
    volume?: number;
  }>;
  intraday_source?: string | null;
  intraday_prev_close?: number | null;
  auction_valid_count?: number;
  auction_total_count?: number;
  account?: {
    capital: number;
    used_position_pct: number;
    available_position_cap: number;
    effective_single_cap: number;
    cooling_off_active: boolean;
    cooling_off_reason: string | null;
  };
  trade_summary?: {
    total_trades: number;
    win_rate: number | null;
    sample_warning: boolean;
    sample_warning_text: string | null;
    total_net_pnl: number;
    avg_pnl: number;
    latest_rolling_ev: number | null;
  };
}

export interface KlineBar {
  date: string;
  open: number;
  close: number;
  high: number;
  low: number;
  volume: number;
  pct_change: number;
  ma5: number | null;
  ma10: number | null;
  ma20: number | null;
}

export interface IntradayBar {
  time: string;
  price: number;
  vwap: number;
  volume: number;
}

export interface KlineResponse {
  code: string;
  name: string;
  period: "day" | "intraday";
  source: string;
  trade_date?: string;
  status: "OK" | "MISSING";
  prev_close: number | null;
  limit_up_price: number | null;
  bars: KlineBar[];
  intraday: IntradayBar[];
}

export interface OrderbookLevel {
  price: number;
  hands: number;
  amount_wan: number;
}

export interface LiveQuoteLookup {
  stock_code: string;
  stock_name: string;
  prev_close: number;
  open_price: number;
  current_price: number;
  limit_up_price: number;
  exact_limit_up_pct: number;
  pct_change: number;
  vwap: number;
  turnover_pct: number;
  float_cap_yi: number | null;
  vol_ratio: number | null;
  bids: OrderbookLevel[];
  asks: OrderbookLevel[];
  source: string;
  quote_time: string;
}

export interface WatchlistItem {
  id: number;
  trade_date: string;
  stock_code: string;
  stock_name: string;
  sector: string;
  board_position: string;
  prev_close: number;
  limit_up_price: number;
  exact_limit_up_pct: number;
  float_cap_yi: number;
  auction_pct: number | null;
  auction_vol_ratio: number | null;
  auction_quote_state?: "manual" | "before" | "loading" | "not_ready" | "missing" | "failed" | "ready" | "needs_book" | "checked";
  auction_quote_source?: string | null;
  auction_status: string;
  auction_note: string | null;
  trigger_mode: "MODE_A_SWEEP" | "MODE_B_SEAL";
  reason_tag: string | null;
  reason_source: string | null;
  is_active: boolean;
  risk_announcements: Array<{
    id: number;
    title: string;
    risk_tags: string[];
    source_name: string;
    published_at: string;
    origin_url: string;
  }>;
  live: {
    current_price: number;
    pct_change: number;
    vwap: number;
    vwap_bias_pct: number;
    dist_to_lu_pct: number;
    turnover_pct: number;
    ask1_amount_wan: number;
    ask1_decay_3s_pct: number;
    ask1_to_5_total_wan: number;
    seal_amount_wan: number;
    sealed_seconds: number;
    broken_count: number;
    max_pullback_after_break_pct: number;
    stale: boolean;
    status: "STALE" | "WATCHING" | "P3_PREPARE" | "P2_TRIGGER" | "P0_BLOCKED" | "DATA_BLOCKED" | "CAP_BLOCKED" | "REVERSE_VETO";
    reverse_veto_reason: string | null;
    p0_blocked: boolean;
    bids?: OrderbookLevel[];
    asks?: OrderbookLevel[];
    orderbook_source?: string;
    quote_time?: string;
  } | null;
}

export interface WatchlistResponse {
  trade_date: string | null;
  auction_ready: boolean;
  auction_auto?: boolean;
  risk: MarketRisk;
  entry_status?: ShortEntryStatus;
  effective_single_cap: number;
  cooling_off_active: boolean;
  data_source_label: string;
  is_snapshot_delayed: boolean;
  items: WatchlistItem[];
}

export interface WatchlistCandidateBatch {
  id: string;
  stock_codes: string[];
  results: Array<
    | { stock_code: string; stock_name: string; id: number; already_added: boolean }
    | { stock_code: string; stock_name?: string; error: string }
  > | null;
}

export interface WatchlistCandidatesResponse {
  trade_date: string;
  updated_at: string;
  source: string;
  items: Array<{
    stock_code: string;
    stock_name: string;
    sector: string;
    streak: number;
    in_watchlist: boolean;
  }>;
}

export interface OpenPosition {
  id: number;
  stock_code: string;
  stock_name: string;
  buy_date: string;
  buy_price: number;
  shares: number;
  prev_close: number;
  limit_up_price: number;
  was_sealed_yesterday: boolean;
  board_position: string;
  trigger_mode: string;
  is_disciplined: boolean;
  violation_reason: string | null;
  quote_time?: string | null;
  current_price: number | null;
  open_price: number | null;
  vwap: number | null;
  market_value: number | null;
  float_pnl: number | null;
  float_pnl_pct: number | null;
  exit_discipline: {
    tier: string;
    action: string;
    open_pct: number | null;
    current_pct: number | null;
    below_vwap: boolean | null;
    guidance: string;
  };
}

export interface TradeLogItem {
  id: number;
  stock_code: string;
  stock_name: string;
  trade_date: string;
  buy_price: number;
  sell_price: number;
  shares: number;
  commission: number;
  transfer_fee: number;
  stamp_duty: number;
  fee_total: number;
  gross_pnl: number;
  net_pnl: number;
  pnl_pct: number;
  emotion_temp: number | null;
  emotion_cycle: string | null;
  market_seal_rate: number | null;
  board_position: string;
  trigger_mode: string;
  was_broken_board: boolean;
  is_disciplined: boolean;
  violation_reason: string | null;
}

export interface GroupStat {
  label?: string;
  count: number;
  win_rate: number | null;
  net_pnl: number;
}

export interface TradeAnalytics {
  total_trades: number;
  win_count: number;
  loss_count: number;
  win_rate: number | null;
  sample_warning: boolean;
  sample_warning_text: string | null;
  total_net_pnl: number;
  avg_pnl: number;
  avg_win: number;
  avg_loss: number;
  profit_loss_ratio: number | null;
  latest_rolling_ev: number | null;
  rolling_ev_curve: Array<{
    trade_index: number;
    trade_date: string;
    stock_name: string;
    ev_pct: number;
    net_pnl: number;
    cum_pnl: number;
  }>;
  cooling_off_active: boolean;
  cooling_off_reason: string | null;
  consecutive_broken_losses: number;
  consecutive_wins: number;
  disciplined_stats: GroupStat;
  undisciplined_stats: GroupStat;
  by_board_position: GroupStat[];
  by_trigger_mode: GroupStat[];
}

export interface ExitTrackingParameters {
  weak_open_pct: number;
  strong_open_pct: number;
  weak_wait_minutes: number;
  flat_wait_minutes: number;
  flat_target_pct: number;
}

export interface ExitTrackingProfile {
  parameters: ExitTrackingParameters;
  defaults: ExitTrackingParameters;
  limit_up_defensive_preset?: {
    exit_policy: "fixed_bracket";
    fixed_exit: FixedBacktestExit;
    selection: LimitUpSelection;
    horizon_minutes: number;
  };
}

interface FixedBacktestExit {
  stop_loss_pct: number;
  take_profit_pct: number;
}

interface LimitUpSelection {
  include_broken?: boolean;
  min_streak: number;
  max_streak: number | null;
  shares: number;
  min_price?: number | string | null;
  max_price?: number | string | null;
  min_market_cap_yi?: number | string | null;
  max_market_cap_yi?: number | string | null;
}

export type ExitBacktestInput = ({
  csv_text: string;
  replay_id?: never;
  source?: never;
  limit_up?: never;
} | {
  replay_id: string;
  csv_text?: never;
  source?: never;
  limit_up?: LimitUpSelection;
} | {
  source: "positions";
  csv_text?: never;
  replay_id?: never;
  limit_up?: never;
} | {
  source: "limit_up";
  csv_text?: never;
  replay_id?: never;
  limit_up: LimitUpSelection;
}) & {
  experiment: ExitTrackingParameters;
  start_date: string | null;
  end_date: string | null;
  horizon_minutes: number;
  optimize: boolean;
  include_timeline?: boolean;
  exit_policy?: "tracking" | "fixed_bracket";
};

interface ExitBacktestWindow {
  start_date: string;
  end_date: string;
  sessions: number;
  samples: number;
}

export interface ExitBacktestMetrics {
  parameters: ExitTrackingParameters;
  fixed_exit?: FixedBacktestExit;
  net_pnl: number;
  return_pct: number;
  win_rate: number;
  triggered: number;
  valued_at_end: number;
}

export interface ExitBacktestCoverage {
  available_sessions: string[];
  included_samples: number;
  included_sessions: number;
  available_entry_dates?: string[];
  archived_sessions?: string[];
  archived_samples?: number;
  include_broken?: boolean;
  broken_samples?: number;
  requested_start_date?: string | null;
  requested_end_date?: string | null;
  entry_days?: Array<{
    buy_date: string;
    session_date: string | null;
    source: "fuyao" | "eastmoney" | null;
    status: "loaded" | "missing_pool" | "missing_break_pool" | "unavailable_session";
    break_source?: "fuyao" | "eastmoney" | null;
    broken_matches?: number;
    matched: number | null;
    missing_minutes?: "entry" | "exit" | "pending_exit" | null;
  }>;
  excluded: Array<{
    position_id: number | null;
    stock_code: string;
    stock_name: string;
    buy_date: string;
    session_date: string;
    reason: "demo" | "invalid_entry" | "ambiguous_close" | "unavailable_session" | "missing_market" | "incomplete_window"
      | "missing_entry_market" | "unfilled_entry" | "outside_price_range" | "outside_market_cap_range" | "missing_market_cap";
  }>;
}

export interface ExitBacktestResult {
  replay_id: string;
  timeline_id?: string;
  optimization_progress?: Array<{ trial: number; net_pnl: number; parameters: ExitTrackingParameters }>;
  coverage?: ExitBacktestCoverage;
  observation_minutes: number;
  excluded_samples: number;
  omitted_sessions: number;
  comparison: ExitBacktestWindow;
  training: ExitBacktestWindow | null;
  trials: number;
  by_close?: Array<{ sealed: boolean; samples: number; baseline: ExitBacktestMetrics; experiment: ExitBacktestMetrics }>;
  baseline: ExitBacktestMetrics;
  experiment: ExitBacktestMetrics;
  optimized: ExitBacktestMetrics | null;
}

export type TimelinePhase = "full" | "training" | "comparison";
export type TimelineScheme = "baseline" | "experiment" | "optimized";

export interface TimelineSample {
  id: number;
  code: string;
  name: string;
  buy_date: string;
  session_date: string;
  filled: boolean;
  closed_sealed?: boolean;
}

export interface TimelineProfit {
  net: number;
  realized: number;
  floating: number;
  valued: number;
}

export interface TimelineFrame {
  moment: string;
  operations: Record<string, number>;
  signals: Record<string, number>;
  market: Partial<Record<"up" | "down" | "flat", number>>;
  pnl: TimelineProfit;
  pending: number;
  holding: number;
  highlights: Array<{ id: number; operation: string }>;
}

export interface BacktestTimeline {
  frames: TimelineFrame[];
  samples: TimelineSample[];
}

export interface StockTimelineFrame {
  moment: string;
  operation: string;
  position: string;
  guidance: string;
  price: string | number | null;
  vwap: string | number | null;
  pct: number | null;
  change: string | number | null;
  signal: string | null;
  tier: string | null;
  pnl: TimelineProfit;
}

export interface StockTimeline {
  sample: TimelineSample;
  shares: number | null;
  buy_price: string | number | null;
  prev_close: string | number | null;
  frames: StockTimelineFrame[];
}

export interface NewsEventItem {
  id: number;
  stock_code: string | null;
  stock_name: string | null;
  important: boolean;
  origins: Array<{ name: string; url: string; id: string; published_at: string; observed_at?: string }>;
  event_type: "ANNOUNCEMENT" | "ANNOUNCEMENT_RISK" | "CATALYST_NEWS" | "LIMIT_UP_REASON";
  risk_tags: string[];
  source_name: string;
  published_at: string;
  title: string;
  summary: string | null;
  origin_url: string;
  priority: number;
}

export interface PushSubItem {
  strategy: "long" | "short" | "both";
  important_only: boolean;
  news_keywords: string[];
  id: number;
  channel_type: string;
  endpoint: string;
  device_label: string;
  sub_levels: Record<string, boolean>;
  dnd_enabled: boolean;
  dnd_start: string;
  dnd_end: string;
  is_active: boolean;
  updated_at: string | null;
}

export interface AlertHistoryItem {
  id: number;
  unread: boolean;
  strategy: "shared" | "long" | "short";
  level: string;
  stock_code: string | null;
  stock_name: string | null;
  title: string;
  body: string;
  source_footer: string;
  target_url: string;
  channel_summary: string;
  delivery_status: string;
  error_detail: string | null;
  created_at: string | null;
}
