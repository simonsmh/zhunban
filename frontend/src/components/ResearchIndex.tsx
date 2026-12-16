"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowUp, ChevronRight, ListTree } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Command, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import type { Report } from "@/lib/investing";
import { pushSection } from "@/lib/marketPaths";

type Chapter = { id: string; name: string; description: string; available?: boolean; open?: () => void };
type IndexProps = { report: Report; openBalance?: () => void };

function chapters(report: Report, openBalance?: () => void) {
  const cross = report.diversification;
  const groups: { name: string; items: Chapter[] }[] = [
    { name: "收益与风险", items: [
      { id: "research-start", name: "策略总览", description: "换策略和回测区间，查看净值曲线" },
      { id: "comparison", name: "同区间对照", description: "哪种策略回撤更小，多久能回本" },
      { id: "attribution", name: "收益归因", description: "每只基金赚了多少，费用扣了多少" },
      { id: "entries", name: "不同月份入场", description: "换个时间买，持有结果会怎样", available: !!report.entries },
      { id: "years", name: "逐年收益", description: "逐年对比沪深 300，检查动量参数" },
    ] },
    { name: "配置与比较", items: [
      { id: "balance-study", name: "股债金试验", description: "七组固定配比，比较纳指、恒生和减金增债",
        available: !!openBalance, open: openBalance },
      { id: "diversification", name: "跨市场分散", description: "加入标普 500 后的收益和回撤", available: !!cross },
      { id: "cross-sources", name: "跨市场收益差", description: "基金、隔夜和日内各贡献多少", available: !!cross },
      { id: "capital", name: "本金与调仓频率", description: "不同资金量按月或按季调仓的差别", available: !!cross?.capital },
      { id: "replication", name: "同指数基金", description: "换只标普 500 ETF，结果还成立吗", available: !!cross?.replication },
      { id: "allocation", name: "股、金、债配比", description: "比较不同资产比例的历史表现", available: !!report.allocation },
    ] },
    { name: "跟踪与核验", items: [
      { id: "forward", name: "登记后跟踪", description: "核对预先登记的目标与开盘价", available: !!report.forward },
      { id: "paired", name: "跨市场登记", description: "跟踪沪深与标普的模拟组合", available: !!report.paired },
      { id: "execution", name: "成交与溢价公告", description: "开盘成交、溢价提示和买入限制", available: !!cross?.execution },
      { id: "ledger", name: "最近调仓", description: "查看成交记录，导出交易流水" },
      { id: "method", name: "数据和计算方法", description: "了解数据来源、费用假设和局限" },
    ] },
  ];
  return groups.map(group => ({ ...group, items: group.items.filter(item => item.available !== false) }));
}

function reveal(id: string) {
  const target = document.getElementById(id);
  if (!target) return;
  if (target instanceof HTMLDetailsElement) target.open = true;
  target.tabIndex = -1;
  target.focus({ preventScroll: true });
  if (id === "research-start") window.scrollTo({ top: 0, behavior: "instant" });
  else target.scrollIntoView({ block: "start", behavior: "instant" });
}

const normalize = (text: string) => text.normalize("NFKC").toLowerCase().replace(/\s/g, "").replaceAll("实验", "试验");
function Directory({ report, openBalance }: IndexProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const pending = useRef<Chapter | null>(null);
  const terms = query.trim().split(/\s+/).map(normalize);
  const matches = chapters(report, openBalance).map(group => ({
    ...group,
    items: group.items.filter(item => {
      const text = normalize(item.name + item.description + group.name);
      return terms.every(term => text.includes(term));
    }),
  })).filter(section => section.items.length);
  return <Dialog open={open} onOpenChange={next => {
    if (next) { pending.current = null; setQuery(""); }
    setOpen(next);
  }} onOpenChangeComplete={visible => {
    if (visible || !pending.current) return;
    const { id, open } = pending.current;
    pending.current = null;
    if (open) return open();
    pushSection("/research", id);
    reveal(id);
  }}>
    <DialogTrigger render={<Button variant="outline" className="research-index" aria-label="研究目录"/>}>
      <ListTree data-icon="inline-start"/><span>研究目录</span><span>目录</span>
    </DialogTrigger>
    <DialogContent className="study-directory" centered={false} showCloseButton={false}
      initialFocus={type => type === "touch" ? title.current : input.current}
      finalFocus={() => pending.current ? false : true}>
      <DialogDescription className="sr-only">输入关键词或选一个章节。关闭后保留当前策略和区间。</DialogDescription>
      <Command shouldFilter={false} label="研究目录" loop>
        <div className="find-row">
          <DialogTitle ref={title} tabIndex={-1}>研究目录</DialogTitle>
          <CommandInput ref={input} placeholder="搜索收益、风险、溢价…" value={query} onValueChange={setQuery}/>
          <DialogClose render={<Button variant="ghost" size="sm"/>}>取消</DialogClose>
        </div>
        <CommandList aria-label="跳至研究章节">
          {matches.map(group => <CommandGroup key={group.name} heading={group.name}>
            {group.items.map(item => <CommandItem key={item.id} value={item.id} onSelect={() => {
              pending.current = item;
              setOpen(false);
            }}>
              <span>{item.name}<small>{item.description}</small></span><ChevronRight aria-hidden/>
            </CommandItem>)}
          </CommandGroup>)}
        </CommandList>
        {!matches.length && <p className="empty" role="status">没有匹配的章节，试试“回撤”或“标普”。</p>}
      </Command>
    </DialogContent>
  </Dialog>;
}

export default function ResearchIndex({ report, openBalance }: IndexProps) {
  const available = chapters(report).flatMap(group => group.items.map(item => item.id)).join(",");
  useEffect(() => {
    let frame = 0;
    const follow = () => {
      cancelAnimationFrame(frame);
      const id = location.hash.split("#").at(-1);
      if (!id || !available.split(",").includes(id)) return;
      frame = requestAnimationFrame(() => reveal(id));
    };
    follow();
    window.addEventListener("hashchange", follow);
    return () => { cancelAnimationFrame(frame); window.removeEventListener("hashchange", follow); };
  }, [available]);
  return <nav className="study-nav" aria-label="研究章节">
    <Directory report={report} openBalance={openBalance}/>
    <a href="#comparison" aria-label="策略对照"><span>策略对照</span><span>对照</span></a>
    <a href="#attribution" aria-label="收益归因"><span>收益归因</span><span>归因</span></a>
    {report.diversification && <a href="#diversification">跨市场</a>}
    {report.forward && <a href="#forward" aria-label="登记后跟踪"><span>登记后跟踪</span><span>跟踪</span></a>}
    <button type="button" onClick={() => reveal("research-start")} title="返回顶部" aria-label="返回策略选择"><ArrowUp/><span>改策略</span></button>
  </nav>;
}
