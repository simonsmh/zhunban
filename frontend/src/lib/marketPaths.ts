// Only pages that share MarketViews may switch using browser history alone.
const paths = ["/", "/etf", "/research", "/lab", "/market", "/news"] as const;
export type MarketPath = typeof paths[number];

export function isMarketPath(path: string): path is MarketPath {
  return paths.some(value => value === path);
}

// A native fragment jump creates an empty history state. Next can then miss
// Back from another screen, leaving the right URL with the wrong page.
export function pushMarketURL(href: string) {
  const before = new URL(location.href);
  const next = new URL(href, before);
  if (before.href === next.href) return;
  history.pushState(null, "", next);
  if (before.pathname === next.pathname && before.search === next.search && before.hash !== next.hash) {
    window.dispatchEvent(new HashChangeEvent("hashchange", { oldURL: before.href, newURL: next.href }));
  }
}

export function pushSection(page: MarketPath, id: string) {
  const hash = id ? "#" + id : "";
  // The standalone viewer owns its outer hash and doesn't use Next.
  if (location.hash.startsWith("#/")) location.hash = page + hash;
  else pushMarketURL(location.pathname + location.search + hash);
}
