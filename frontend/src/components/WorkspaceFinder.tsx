"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { ArrowUpRight, Search, ChartNoAxesCombined, CornerDownLeft, type LucideIcon } from "lucide-react";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Command, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Button } from "@/components/ui/button";
import { useBoard } from "@/lib/board";
import { fundTokens, matchesFund } from "@/lib/fundDirectory";
import type { Etfs } from "@/lib/investing";

type Destination = { href: string; name: string; icon: LucideIcon };
const guide: Record<string, [string, string]> = {
  "/": ["大盘与快讯", "首页 总览 行情"],
  "/etf": ["查价格、费率和成交额", "基金 分组 自选 量比"],
  "/lab": ["试算本金、月投和历史盈亏", "组合 定投 收益率 画曲线 投资 复利 AI 模拟 回撤 账本 收益"],
  "/lab/balance": ["年化研究 · 七组固定配比的年化与回撤", "长投 组合 标普 纳指 恒生 黄金 国债 固定配比 股债金实验 历史快照 减金增债"],
  "/research": ["对照策略的长期表现", "长期 基准 年化率 比较 复合收益 分散 归因"],
  "/market": ["指数走势、涨跌和连板", "上证指数 深证成指 创业板 大盘 情绪 指数 分时"],
  "/watchlist": ["看候选，准备交易计划", "预案 股票 涨停 自选 竞价 计划"],
  "/portfolio": ["跟踪持仓和已结算交易", "持仓 卖出 记录 盈亏 股票 结算"],
  "/backtest": ["比较涨停股离场规则", "短线 回测 隔夜 分钟 炸板 卖出"],
  "/news": ["读快讯与公告", "新闻 消息 精选 重要"],
  "/alerts": ["设置关键词和风险提醒", "订阅 推送 免打扰 未读 通知 提示"],
  "/logs": ["查看 09:25 竞价调度和取价记录", "日志 竞价日志 心跳 竞价 调度 取价 失败 诊断 0925"],
  "/archive": ["核对离线研究资料", "下载 明细 CSV"],
};

const normalize = (s: string) => s.normalize("NFKC").toLowerCase().replace(/\s+/g,"").replace(/^(sh|sz)(\d{6})$/, "$2.$1");
function matchFunds(board: Etfs | undefined, tokens: string[]) {
  if (!tokens.length || !board) return [];
  return board.items.flatMap(row => {
    const code = row.thscode.toLowerCase(), name = normalize(row.name);
    if (!matchesFund(row, board.profiles?.items[row.thscode], tokens)) return [];
    const priority = code.startsWith(tokens[0]) ? 0 : name.startsWith(tokens[0]) ? 1 : 2;
    return [{ row, priority }];
  }).sort((a,b) => a.priority - b.priority || a.row.thscode.localeCompare(b.row.thscode));
}

const searchEvent = "zb:find";
export function SearchControl({ compact = false }: { compact?: boolean }) {
  return <button type="button" aria-label="搜索基金或功能" aria-haspopup="dialog"
    className={compact ? "mobile-find icon-btn" : "desk-find"}
    onClick={() => window.dispatchEvent(new Event(searchEvent))}>
    <Search aria-hidden />{!compact && <>搜索<kbd>Ctrl K</kbd></>}
  </button>;
}

/** The query stays in this dialog. Only a chosen destination enters navigation history. */
export function WorkspaceFinder({ routes, go, funds }: {
  routes: readonly Destination[]; go: (href: string) => void; funds: boolean;
}) {
  const [isOpen, open] = useState(false);
  const [query, change] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const savedFocus = useRef<HTMLElement | null>(null);
  const { data, error, refresh } = useBoard(isOpen && funds);
  const description = useId();
  const tokens = useMemo(() => fundTokens(query), [query]);
  const hits = useMemo(() => matchFunds(data, tokens), [data, tokens]);
  const links = routes.filter(({href,name}) => {
    const text = normalize(name + " " + (guide[href]?.join(" ") || ""));
    return tokens.every(t => text.includes(t));
  });
  useEffect(() => {
    function start() {
      const active = document.activeElement;
      savedFocus.current = active instanceof HTMLElement ? active : null;
      change("");
      open(true);
    }
    function key(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || e.repeat || e.altKey || e.shiftKey ||
        !(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "k" ||
        document.querySelector('dialog[open],[aria-modal=true]:not(.finder),[role=dialog]:not(.finder)')) return;
      e.preventDefault();
      if (isOpen) open(false);
      else start();
    }
    window.addEventListener(searchEvent, start);
    window.addEventListener("keydown",key);
    return () => {
      window.removeEventListener(searchEvent, start);
      window.removeEventListener("keydown",key);
    };
  }, [isOpen]);
  function choose(href:string) {
    open(false);
    savedFocus.current = null;
    go(href);
  }
  return <Dialog open={isOpen} onOpenChange={open}>
    <DialogContent centered={false} className="finder" showCloseButton={false} initialFocus={input} finalFocus={savedFocus}>
      <DialogTitle className="sr-only">搜索基金或功能</DialogTitle>
      <DialogDescription className="sr-only">输入基金代码、名称或功能。用上下方向键选择，按回车打开。</DialogDescription>
      <Command label="搜索基金或功能" shouldFilter={false} loop>
        <div className="find-row">
          <CommandInput ref={input} placeholder={funds ? "基金代码、名称或功能" : "搜索功能"}
            aria-describedby={description} value={query} onValueChange={change} />
          <DialogClose render={<Button variant="ghost" size="sm" />}>取消</DialogClose>
        </div>
        <CommandList aria-label="查找结果">
          {hits.length>0 && <CommandGroup heading={"基金 · "+hits.length+" 只"}>
            {hits.map(({row})=><CommandItem value={row.thscode} key={row.thscode}
              onSelect={() => choose("/etf?code="+encodeURIComponent(row.thscode))}>
              <ChartNoAxesCombined aria-hidden/><span>{row.name}<small>{row.thscode} · {row.retirement?"已清算":row.group}</small></span>
              <CornerDownLeft aria-hidden/>
            </CommandItem>)}
          </CommandGroup>}
          {links.length>0 && <CommandGroup heading="工作台">
            {links.map(({href,name,icon:Icon})=><CommandItem key={href} value={href} onSelect={()=>choose(href)}>
              <Icon aria-hidden/><span>{name}<small>{guide[href]?.[0]}</small></span><ArrowUpRight aria-hidden/>
            </CommandItem>)}
          </CommandGroup>}
        </CommandList>
        <div id={description} className="find-foot" aria-live="polite">
          {error && funds ? <>基金目录暂不可用 <button type="button" className="text-btn" onClick={()=>void refresh()}>重试</button></> :
            !data && funds && tokens.length ? "正在读取基金目录…" :
            !hits.length && !links.length ? "没有匹配项，试试基金代码或更短的关键词" :
            <>{tokens.length ? (hits.length+links.length)+" 项结果" : "可直接输入功能名称"}<span>↑↓ 选择　回车打开　Esc 关闭</span></>}
        </div>
      </Command>
    </DialogContent>
  </Dialog>;
}
