import { useRef, useLayoutEffect, useState, useEffect } from "react";
import { createRoot } from "react-dom/client";
import {
  Bell, ChartNoAxesColumnIncreasing, ChartNoAxesColumn, Flame, Layers3, TrendingUp, ChartSpline,
  FileDown, Menu, Download, LockKeyhole,
} from "lucide-react";
import { SearchControl, WorkspaceFinder } from "@/components/WorkspaceFinder";
import { SmallScreenNav } from "@/components/SmallScreenNav";
import Home from "@/views/Home";
import ETF from "@/views/Etf";
import Research from "@/views/Research";
import Lab from "@/views/Lab";
import Market from "@/views/Market";
import News from "@/views/News";
import Overnight from "@/components/Overnight";
import { direction, number, percent } from "@/lib/investing";
import { Heading, Refresh } from "./controls";
import { data, current } from "./local";

const routes = [
  {href: "/", name: "策略总览", icon: ChartNoAxesColumnIncreasing, mobile: "总览", view: Home},
  {href: "/etf", name: "ETF 观察", icon: Layers3, mobile: "ETF", group: "长期投资", view: ETF},
  {href: "/lab", name: "组合回测", icon: ChartSpline, mobile: "回测", view: Lab},
  {href: "/research", name: "年化研究", icon: TrendingUp, view: Research},
  {href: "/market", name: "市场情绪", icon: Flame, group: "短线交易", view: Market},
  {href: "/backtest", name: "涨停回测", icon: ChartNoAxesColumn, view: Replay},
  {href: "/news", name: "消息中心", icon: Bell, mobile: "消息", view: News},
  {href: "/archive", name: "资料与下载", icon: FileDown, view: Archive},
].filter(item => (item.href !== "/backtest" || data.short) && (item.href !== "/lab" || data.routes["/api/research/lab"]));

function Replay() {
  const s = data.short!;
  const c = s.comparison;
  const fixed = s.experiment.fixed_exit;
  const items = [{ ...s, samples: c.samples, sealed: null }, ...s.by_close];
  return <div className="stack">
    <Heading title="涨停回测" subtitle={"触板后表现 · 数据截至 " + data.routes["/api/backtests/overnight"]!.report.through}>
      <Refresh />
    </Heading>
    <Overnight visible />
    <section className="panel list-panel" id="minute-study">
      <div className="row-between wrap">
        <h2>次日开盘后 {s.observation_minutes} 分钟的模拟退出</h2>
        <a className="button" href="/api/archive/replay" download><Download />全部 {c.samples} 笔 CSV</a>
      </div>
      <p className="muted">退出观察日为 {c.start_date} 至 {c.end_date}，共 {c.sessions} 个交易日。
        按真实分时、每笔 {s.shares} 股模拟，含双边税费。基准依据开盘强弱和分时均价退出，
        对照为止损 {fixed.stop_loss_pct}%、止盈 +{fixed.take_profit_pct}%。</p>
      <div className="table-scroll"><table className="clean-table numeric">
        <thead><tr><th>收盘结果</th><th>样本</th><th>基准净收益</th><th>固定止盈止损</th>
          <th>基准净盈亏（元）</th><th>触发退出</th><th>期末估值</th></tr></thead>
        <tbody>{items.map((row, i) => <tr key={i}>
          <td>{i === 0 ? "全部" : row.sealed ? "封板" : "炸板"}</td><td>{row.samples}</td>
          <td className={direction(row.baseline.return_pct)}>{percent(row.baseline.return_pct)}</td>
          <td className={direction(row.experiment.return_pct)}>{percent(row.experiment.return_pct)}</td>
          <td>{number(row.baseline.net_pnl)}</td><td>{row.baseline.triggered}</td><td>{row.baseline.valued_at_end}</td>
        </tr>)}</tbody>
      </table></div>
      <p className="footnote">收盘结果属于事后分组，挂单时无法预知。触板不保证排队成交，
        未触发退出时按窗口末价估值。样本短，不推算年化。</p>
    </section>
  </div>;
}

const topics = [
  ["archive", "跨市场分散", "在股票总仓位不变的情况下，把一半沪深 300 换为境内标普 500 ETF。核对同一市场的不同报价、历史交易和基金价差。",
    [["diversification", "对照与局限"], ["cross-sources", "基金与时段归因"], ["paired", "跨市场登记与记录"]]],
  ["capital", "本金与调仓频率", "查看本金从 1 万至 50 万元时，整手、最低佣金和成交量怎样影响月度与季度调仓。",
    [["capital", "查看本金对照"]]],
  ["peer", "标普 500 同指数复核", "使用跟踪同一指数的其他产品，检查回撤、费用、停牌和期末按净值重估的影响。",
    [["replication", "同指数替换结果"]]],
  ["execution", "执行时点与溢价警示", "对照调仓日开盘和收盘成交，核对警示日期、暂停增持次数及每日持仓。",
    [["execution", "查看执行对照"]]],
] as const;

function Archive() {
  const report = data.routes["/api/research"].report!;
  return <div className="stack">
    <Heading title="资料与下载" subtitle={"快照生成于 " + data.asof + " · 北京时间"}><Refresh /></Heading>
    <section className="panel list-panel">
      <h2>归档范围</h2>
      <p>历史收益截至 {report.as_of}。行情、快讯、公告和净值分别标注时点。离线页支持筛选、切换研究区间、
        查看明细和下载。打开外部原文需要网络。</p>
      <div className="tools">
        <a className="text-btn" href="#/research">年化与逐月入场</a>
        {Boolean(data.routes["/api/research/lab"])&&<><a className="text-btn" href="#/lab">组合回测与月投</a>
          <a className="text-btn" href="#/lab#region">两地股票分配</a>
          <a className="text-btn" href="#/lab#paper">AI 登记后对照</a></>}
        {report.forward && <a className="text-btn" href="#/research#forward">模型登记与目标</a>}
        {report.allocation && <a className="text-btn" href="#/research#allocation">股金债配置</a>}
        {data.short && <a className="text-btn" href="#/backtest">触板与隔夜</a>}
      </div>
      <p className="muted">切换策略后，可在对应区域下载成交和入场明细。历史数据仅供研究，不能代表未来收益。</p>
    </section>
    {topics.map(([path, title, note, links]) => {
      const files = Object.keys(data.files).filter(k => k.startsWith("/api/" + path + "/") && !k.endsWith("replay"));
      if (!files.length) return null;
      return <section key={path} className="panel list-panel">
        <h2>{title}</h2><p>{note}</p>
        <div className="tools">{files.map(k => <a className="button" key={k} href={k} download>
          <Download />{k.split("/").at(-1)} CSV</a>)}</div>
        <div className="tools">
          {links.map(([id, title]) => <a key={id} className="text-btn" href={"#/research#" + id}>{title}</a>)}
          {path === "archive" && <a className="text-btn" href="#/etf?code=513500.SH#disclosure">513500 公告与净值</a>}
          {path === "peer" && <a className="text-btn" href="#/etf?group=标普500">查看四只标普 500 ETF</a>}
        </div>
      </section>;
    })}
    <Online />
  </div>;
}

function Online() {
  return <section className="panel list-panel">
    <h2><LockKeyhole />在线工作台功能</h2>
    <p>离线文件只读。打开实时版即可设置自选和提醒、记录交易或查看更新，默认无需登录。</p>
    <p className="muted">长期策略可跟踪 ETF 成交、公告和年化模型。短线策略可查看预案、持仓归因和风险提醒。
      消息中心可按关键词跟踪快讯。离线文件不包含个人持仓，也不会发出订单。</p>
    <div className="tools"><a className="text-btn" href="#/">返回总览</a>
      <a className="text-btn" href="#/archive">查看归档明细</a></div>
  </section>;
}

function reveal(id: string) {
  if (id === "research-start") {
    scrollTo(0, 0);
    return;
  }
  const item = document.getElementById(id);
  if (item instanceof HTMLDetailsElement) item.open = true;
  item?.scrollIntoView({block: "start", behavior: "instant"});
}

function App() {
  const [hash, go] = useState(current);
  const [menu, toggle] = useState(false);
  const menuToggle = useRef<HTMLButtonElement>(null);
  const part = new URL(hash, "https://offline.invalid");
  const route = routes.find(r => r.href === part.pathname);
  const View = route?.view || Online;
  useEffect(() => {
    const onHash = () => { go(current()); toggle(false); };
    const auth = () => { location.hash = "/account"; };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") toggle(false); };
    window.addEventListener("hashchange", onHash);
    window.addEventListener("zb:login", auth);
    window.addEventListener("keydown", esc);
    return () => {
      window.removeEventListener("hashchange", onHash);
      window.removeEventListener("zb:login", auth);
      window.removeEventListener("keydown", esc);
    };
  }, []);
  useLayoutEffect(() => {
    document.title = "准板 · " + (route?.name || "在线账户功能") + " · 离线快照";
    if (part.pathname === "/lab" && Number.isFinite(history.state?.valuationReturn)) return;
    if (!part.hash) scrollTo(0, 0);
    // A nested link such as #/etf?code=513500.SH#disclosure must land after the fund panel mounts.
    let inner = 0;
    const frame = requestAnimationFrame(() => {
      inner = requestAnimationFrame(() => {
        if (part.hash) reveal(part.hash.slice(1));
        else if (!part.search) scrollTo(0, 0);
      });
    });
    return () => { cancelAnimationFrame(frame); cancelAnimationFrame(inner); };
  }, [hash, route, part.hash, part.search]);
  const link = (item: typeof routes[number], small = false) => (
    <a key={item.href} href={"#" + item.href} aria-current={route === item ? "page" : undefined}
      className="nav-link" onClick={() => { toggle(false); scrollTo(0, 0); }}>
      <item.icon strokeWidth={1.9} aria-hidden />{small ? item.mobile : item.name}
    </a>
  );
  return <div className="workspace">
    <WorkspaceFinder routes={routes} funds go={href=>{toggle(false);location.hash=href;scrollTo(0,0);}}/>
    <SmallScreenNav open={menu} setOpen={toggle} trigger={menuToggle}>
    <aside className={"rail " + (menu ? "expanded" : "")}>
      <a className="brand" href="#/" onClick={() => toggle(false)}><span>板</span>准板</a>
      <SearchControl/>
      <nav aria-label="策略导航">{routes.map(r => <div key={r.href}>
        {r.group && <div className="nav-section">{r.group}</div>}{r.href === "/news" && <hr />}{link(r)}
      </div>)}</nav>
      <footer><div><i />离线快照 · 只读</div><p>{data.asof}</p></footer>
    </aside>
    </SmallScreenNav>
    <main className="page-area"><View key={part.pathname === "/news" ? part.pathname : part.pathname + part.search} /></main>
    <nav className="bottom-bar" aria-label="底部导航">{routes.filter(r => r.mobile).map(r => link(r, true))}
      <button className="nav-link" ref={menuToggle} aria-haspopup="dialog" data-current={!!route&&!route.mobile} aria-label="全部功能" aria-expanded={menu} onClick={() => toggle(!menu)}>
        <Menu />更多
      </button>
    </nav>
  </div>;
}

document.addEventListener("click", event => {
  const target = (event.target as Element)?.closest("a");
  if (!target) return;
  const link = target.getAttribute("href") || "";
  if (link.startsWith("/api/")) {
    event.preventDefault();
    const pair = data.files[link];
    if (!pair) { alert("此文件未收录于本次快照。"); return; }
    const dl = document.createElement("a");
    dl.href = URL.createObjectURL(new Blob([pair[1]], {type: "text/csv;charset=utf-8"}));
    dl.download = pair[0];
    document.body.append(dl);
    dl.click();
    dl.remove();
    setTimeout(() => URL.revokeObjectURL(dl.href), 1500);
  } else if (link.startsWith("#") && !link.startsWith("#/")) {
    event.preventDefault();
    reveal(link.slice(1));
  } else if (link === location.hash && link.startsWith("#/")) {
    const id = link.slice(1).split("#")[1];
    if (id) reveal(id);
  }
});
createRoot(document.getElementById("root")!).render(<App />);
