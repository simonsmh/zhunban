import type { WatchlistItem } from "./types";

type Auction = Pick<WatchlistItem, "auction_status" | "auction_pct" | "auction_quote_state">;

export function auctionLabel(item: Auction, ready: boolean): string {
  // Older backends only supply a manual result; never call a pending null a failure.
  if (item.auction_status !== "PENDING") return item.auction_pct == null ? "暂无核对记录" : "";
  if (!ready || item.auction_quote_state === "before") return "等待目标日 09:25";
  if (item.auction_quote_state === "needs_book") return "缺竞价盘口，暂停信号";
  if (item.auction_pct != null) return "待手动核对";
  switch (item.auction_quote_state) {
    case "loading": return "正在获取…";
    case "not_ready": return "等待竞价结果发布";
    case "missing": return "暂无当日竞价成交数据";
    case "failed": return "行情源暂不可用，稍后自动重试";
    default: return "待竞价核对";
  }
}
