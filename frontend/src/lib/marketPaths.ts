// Only pages that share MarketViews may switch using browser history alone.
const paths = ["/", "/etf", "/research", "/lab", "/market", "/news"] as const;
export type MarketPath = typeof paths[number];

export function isMarketPath(path: string): path is MarketPath {
  return paths.some(value => value === path);
}
