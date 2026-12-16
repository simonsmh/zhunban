"use client";

import { useLayoutEffect, useRef, useState, type FormEvent, type MouseEvent, type ReactNode } from "react";
import { useLinkStatus } from "next/link";
import Link from "@/components/WorkspaceLink";
import { usePathname, useRouter } from "next/navigation";
import {
  Scale, Bell, Bookmark, ChartNoAxesColumnIncreasing, ChartNoAxesColumn, ChevronRight, Flame, Layers, Layers3, List, LoaderCircle, ChartSpline,
  LogOut, Menu, ScrollText, ShieldCheck, ShieldAlert, TrendingUp, X, type LucideIcon,
} from "lucide-react";
import { SearchControl, WorkspaceFinder } from "./WorkspaceFinder";
import { SmallScreenNav } from "./SmallScreenNav";
import { request } from "@/lib/api";
import { balancePath } from "@/lib/balanceStudy";
import { isMarketPath, pushMarketURL } from "@/lib/marketPaths";
import { prepareRoute, readAlerts, useResource } from "@/lib/resource";
import type { Session } from "@/lib/investing";
import { useMarket, useSession } from "./MarketProvider";

type Route = { href: string; name: string; icon: LucideIcon; mobile?: string; group?: string };
const navigation: (Route & { children?: Route[] })[] = [
  { href: "/", name: "策略总览", icon: ChartNoAxesColumnIncreasing, mobile: "总览" },
  { href: "/etf", name: "ETF 观察", icon: Layers3, mobile: "ETF", group: "长期投资" },
  { href: "/lab", name: "组合回测", icon: ChartSpline, mobile: "回测" },
  { href: "/research", name: "年化研究", icon: TrendingUp, children: [
    { href: balancePath, name: "股债金试验", icon: Scale },
  ] },
  { href: "/market", name: "市场情绪", icon: Flame, group: "短线交易" },
  { href: "/watchlist", name: "预案与指令", icon: List },
  { href: "/portfolio", name: "持仓与归因", icon: Layers },
  { href: "/backtest", name: "涨停回测", icon: ChartNoAxesColumn },
  { href: "/news", name: "消息中心", icon: Bell, mobile: "消息" },
  { href: "/alerts", name: "提醒订阅", icon: Bookmark },
  { href: "/logs", name: "日志", icon: ScrollText },
];
const routes = navigation.flatMap(route => [route, ...(route.children ?? [])]);
const restricted = ["/portfolio", "/watchlist", "/backtest"];
const scroll = new Map<number | string, number>();

function accessRequired(path: string, session: Session | undefined) {
  if (path === "/logs") return false;
  if (!session) return true;
  if (!session.account && !session.public_market) return true;
  if (restricted.includes(path)) return !session.strategies.includes("short");
  if (!session.public_market && (path === "/etf" || path === "/research" || path === "/lab" || path === balancePath)) return !session.strategies.includes("long");
  return path === "/alerts" && !session.actions.includes("subscribe");
}

function Account({ session, close }: { session?: Session; close: () => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const connected = Boolean(session?.account);
  async function change(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    try {
      const token = String(new FormData(event.currentTarget).get("token") ?? "").trim();
      await request("/api/session", connected ? { method: "DELETE" } :
        { method: "POST", body: JSON.stringify({ token }) });
      try {
        sessionStorage.removeItem("zhunban.watchlist.candidate-batch");
        localStorage.setItem("zb:session", String(Date.now()));
      } catch { /* Storage is optional. */ }
      location.reload();
    } catch {
      setError(connected ? "退出失败，请检查连接" : "请检查访问令牌和连接");
      setBusy(false);
    }
  }
  return (
    <form className="auth-form" onSubmit={change}>
      <div className="row-between"><h2>{connected ? "账户权限" : "账户授权"}</h2>
        <button className="icon-btn" type="button" onClick={close} aria-label="关闭"><X /></button>
      </div>
      {connected ? <>
        <p>{session?.user} · {session?.account}</p>
        <p>{session?.strategies.map(k => k === "long" ? "长期投资" : "短线交易").join("、")} ·
          {session?.actions.includes("write") ? " 可维护自选" : " 只读"}
          {session?.actions.includes("subscribe") && " · 可订阅"}
          {session?.actions.includes("record") && " · 可记账"}</p>
      </> : <>
        <p>授权后可管理个人自选和提醒，查看持仓与交易记录。请使用准板访问令牌。</p>
        <label>访问令牌<input name="token" type="password" autoComplete="current-password" required minLength={24} /></label>
        {session && !session.configured && <p className="warning">服务端尚未配置账户，请先配置 STRATEGY_ACCESS。</p>}
      </>}
      {error && <p className="warning" role="alert">{error}</p>}
      <button type="submit" className="button primary" disabled={busy || (!connected && !session?.configured)}>
        {connected && <LogOut />}{busy ? "处理中…" : connected ? "退出账户" : "登录"}
      </button>
    </form>
  );
}

function NavigationIcon({ icon: Icon }: { icon: LucideIcon }) {
  const { pending } = useLinkStatus();
  return pending ? <LoaderCircle role="status" aria-label="正在打开" className="motion-safe:animate-spin" />
    : <Icon strokeWidth={1.9} aria-hidden />;
}

export function AppShell({ children }: { children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const { overview, wsConnected, toasts, dismissToast, apiError } = useMarket();
  const { data: session, error: sessionError } = useSession();
  const unread = useResource<{count:number}>(session?.actions.includes("subscribe") ? "/api/alerts/unread" : "");
  const count = unread.data?.count ?? 0;
  const [showMenu, setMenu] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const menuToggle = useRef<HTMLButtonElement>(null);
  const askAccess = () => { setMenu(false); dialog.current?.showModal(); };
  const locked = accessRequired(pathname, session);
  const risk = overview?.risk;
  const short = restricted.includes(pathname) || pathname === "/market";
  const displayVeto = short && risk?.risk_p0_veto && risk.cycle_label !== "非交易时段";

  useLayoutEffect(() => {
    const entry = history.state?.workspaceVisit ?? pathname;
    const y = scroll.get(entry);
    if (!location.hash || (pathname === "/lab" && location.hash === "#region"))
      window.scrollTo({ top: location.search ? 0 : y ?? 0, behavior: "instant" });
    const save = () => {
      scroll.set(entry, window.scrollY);
      if (scroll.size > 80) scroll.delete(scroll.keys().next().value!);
    };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setMenu(false); };
    const open = () => { setMenu(false); dialog.current?.showModal(); };
    window.addEventListener("zb:login", open);
    window.addEventListener("scroll", save, { passive: true });
    window.addEventListener("keydown", key);
    return () => {
      window.removeEventListener("zb:login", open);
      window.removeEventListener("scroll", save);
      window.removeEventListener("keydown", key);
    };
  }, [pathname]);

  const navigate = (href: string) => (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    setMenu(false);
    // Explicit menu choices start at the top. History restores the position where the reader left.
    if (!isMarketPath(pathname) || !isMarketPath(href)) scroll.delete(href);
    if (href === pathname) window.scrollTo({ top: 0, behavior: "instant" });
  };
  function find(href: string) {
    setMenu(false);
    const target = href.split(/[?#]/, 1)[0];
    if (!isMarketPath(pathname) || !isMarketPath(target)) scroll.delete(target);
    prepareRoute(target, session);
    if (isMarketPath(pathname) && isMarketPath(target)) {
      pushMarketURL(href);
      window.scrollTo({ top: 0, behavior: "instant" });
    } else router.push(href);
  }
  function section(event: MouseEvent<HTMLDivElement>) {
    if (!isMarketPath(pathname) || event.defaultPrevented || event.metaKey || event.ctrlKey ||
      event.shiftKey || event.altKey || event.button !== 0 || !(event.target instanceof Element)) return;
    const a = event.target.closest<HTMLAnchorElement>('a[href^="#"]');
    if (!a || a.target || a.hasAttribute("download")) return;
    const node = document.getElementById(a.hash.slice(1));
    if (!node) return;
    event.preventDefault();
    pushMarketURL(a.hash);
    if (node instanceof HTMLDetailsElement) node.open = true;
    if (node.tabIndex < 0) node.tabIndex = -1;
    node.focus({ preventScroll: true });
    node.scrollIntoView({ block: "start" });
  }
  const link = ({href, name, icon, mobile}: Route, small = false) => {
    const active = pathname === href;
    const primary = !active && isMarketPath(href) && !accessRequired(href, session);
    const prepare = () => {
      if (active || accessRequired(href, session)) return;
      if (!primary) router.prefetch(href);
      prepareRoute(href, session);
    };
    return <Link key={href} href={href} aria-current={active ? "page" : undefined}
          prefetch={primary} onFocus={prepare} onPointerEnter={prepare} onPointerDown={prepare}
          onClick={navigate(href)} className="nav-link">
      <NavigationIcon icon={icon} />{small ? mobile : name}
      {count > 0 && (small ? href === "/news" : href === "/alerts") &&
        <span className="unread-count" aria-label={count + " 条未读提醒"}>{count > 99 ? "99+" : count}</span>}
    </Link>;
  };

  return (
    <div className="workspace" onClick={section}>
      <a href="#workspace-main" className="skip-nav">跳到主要内容</a>
      <WorkspaceFinder routes={routes.filter(r=> (!session && pathname === "/logs") || !accessRequired(r.href, session))} go={find}
        funds={!accessRequired("/etf", session)}/>
      <SmallScreenNav open={showMenu} setOpen={setMenu} trigger={menuToggle}>
      <aside className={`rail ${showMenu ? "expanded" : ""}`}>
        <Link href="/" prefetch={false} className="brand" onClick={navigate("/")}><span>板</span>准板</Link>
        <SearchControl/>
        <nav aria-label="策略导航">{navigation.map(route => <div key={route.href}>
          {route.group && <div className="nav-section">{route.group}</div>}
          {route.href === "/news" && <hr />}{link(route)}
          {route.children && <div className="nav-children" role="group" aria-label={route.name}>
            {route.children.map(child => link(child))}
          </div>}
        </div>)}</nav>
        <footer>
          {!session && pathname === "/logs" ? <div><ShieldCheck aria-hidden />只读日志</div> :
          <div><i className={wsConnected ? "connected" : ""} />{wsConnected ? "消息通道已连接" : session && !session.account && !session.public_market ? "待账户授权" : "消息通道连接中"}</div>}
          {session?.browser_workspace ? <span className="browser-note">记录仅限本浏览器</span> :
            session && <button onClick={askAccess}><ShieldCheck />{session.account || "只读访问"}</button>}
        </footer>
      </aside>
      </SmallScreenNav>
      <main id="workspace-main" tabIndex={-1} className="page-area">
        <span className="sr-only" role="status">{routes.find(route => route.href === pathname)?.name}</span>
        {displayVeto && <div className="warning" role="alert"><ShieldAlert />{risk.veto_reasons.join(" · ")}</div>}
        {(apiError || sessionError) && <div className="warning" role="status">{apiError || sessionError}</div>}
        {locked ? <section className="panel locked">
          {session && <ShieldCheck size={34} />}
          <h1>{routes.find(r => r.href === pathname)?.name}</h1>
          <p>{!session ? sessionError ? "连接暂时不可用" : "正在加载工作台…" : session.account ? "当前权限未覆盖此功能，可切换到已授权的账户。"
            : "自选、持仓和提醒按账户隔离。登录后即可使用已授权的功能。"}</p>
          {session && <button onClick={askAccess} className="button primary">{session.account ? "查看权限" : "账户授权"}</button>}
          {!session && sessionError && <button className="button" onClick={() => location.reload()}>重新连接</button>}
          {session && pathname !== "/" && <Link href="/" className="text-btn">返回总览</Link>}
        </section> : children}
      </main>
      <nav className="bottom-bar" aria-label="底部导航">
        {routes.filter(r => r.mobile).map(r => link(r, true))}
        <button className="nav-link" ref={menuToggle} aria-haspopup="dialog" data-current={routes.some(r=>r.href===pathname&&!r.mobile)} aria-label="全部功能" aria-expanded={showMenu} onClick={() => setMenu(!showMenu)}>
          <Menu />更多
        </button>
      </nav>
      {session && !session.browser_workspace && <dialog className="account-modal" ref={dialog} onClick={e => { if (e.target === dialog.current) dialog.current.close(); }}>
        <Account session={session} close={() => dialog.current?.close()} />
      </dialog>}
      <div className="toasts" aria-live="polite">
        {toasts.filter(t => t.level!=="NEWS" || !["/news","/alerts"].includes(pathname)).slice(0, 1).map(t => <div key={t.id} className="panel toast" data-level={t.level}>
          <div className="toast-content">
            <Link prefetch={false} href={t.target_url || "/alerts"} onClick={() => {
              dismissToast(t.id);
              void readAlerts([Number(t.id)]).catch(() => undefined);
            }}>
              {t.level === "NEWS" ? <><Bell aria-hidden/><strong>{t.title}</strong></>
                : <><strong>{t.title}</strong><p>{t.body}</p><small>{t.source_footer}</small></>}
            </Link>
            {toasts.length > 1 && <Link className="toast-more" href="/alerts#receipts" prefetch={false}
              onClick={() => toasts.forEach(item => dismissToast(item.id))}>
              另有 {toasts.length - 1} 条提醒，查看全部<ChevronRight />
            </Link>}
          </div>
          <button className="icon-btn" onClick={() => dismissToast(t.id)} aria-label="关闭通知"><X /></button>
        </div>)}
      </div>
    </div>
  );
}
