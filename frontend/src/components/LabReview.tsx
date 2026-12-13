"use client";

import {useRef, useState} from "react";
import {Download, FileCheck2, FolderOpen} from "lucide-react";
import {number, percent} from "@/lib/investing";
import {type LabData, type Scenario} from "@/lib/lab";
import {BookProblem, reviewBook, type ReviewedBook} from "@/lib/labBook";
import {costLabels, csv, download, freqLabels, planName, Sheet} from "./LabControls";

export type Receipt = {params:Scenario; through:string; text:string};

function exportDays(book:ReviewedBook) {
  const d=book.delta;
  const rows=csv([
    ["原账本末日","日期","原组合单位净值","收盘资产（元）","当日追加（元）","区间累计追加（元）",
      "区间累计净盈亏（元）","区间累计收益（%）","区间回撤（%）"],
    ...d.days.map(r=>[book.original.end,r.date,r.nav,r.equity,r.flow,r.added,r.profit,r.return_pct,r.drawdown_pct]),
  ]);
  download("准板-续算-"+d.days[0].date+"至"+book.latest.end+".csv",rows);
}

function Findings({book,load}:{book:ReviewedBook;load:(extend:boolean)=>void}) {
  const {original:s,latest:t,params:p,delta:d}=book;
  const known=d.days.filter(r=>r.date<=book.through).length;
  return <>
    <section className="review-record">
      <div className="row-between wrap">
        <strong>{planName(p)}</strong>
        <span>{book.current?"账本复算一致":"历史数值吻合"}</span>
      </div>
      <p>{s.start} 至 {s.end} · {s.sessions} 个交易日 · {s.trades} 笔成交</p>
      <p>本金 {number(p.capital,0)} 元 · 月投 {number(p.monthlyContribution,0)} 元 · {freqLabels[p.frequency]}调仓
        {p.weights&&" · 配比 "+p.weights.join(" / ")+"%"}{p.liquidityPct?" · 前日限额 "+p.liquidityPct+"%":""}</p>
      <p>{costLabels[p.funding]} · 佣金 {p.commissionBp} bp · 滑点 {p.slippageBp} bp · 最低 {p.minimum} 元
        {p.model!=="off"&&" · 波动目标 "+p.budgetPct+"%"}</p>
      <dl className="review-facts">
        <div><dt>原期末资产</dt><dd>¥{number(s.ending_value)}</dd></div>
        <div><dt>现金 / 应收分红</dt><dd>{number(s.cash)} / {number(s.receivable)}</dd></div>
      </dl>
      {!book.current&&<p>行情已更新。原日账、预测、调仓和成交均已重算。无法核对旧版的全部行情摘要。</p>}
    </section>
    {d.sessions>0?<section className="review-changes">
      <div className="row-between wrap">
        <h3>沿用原持仓续算</h3>
        <button className="text-btn" type="button" onClick={()=>exportDays(book)}><Download/>续算明细</button>
      </div>
      <p>{d.days[0].date} 至 {t.end} · {d.sessions} 个交易日 · {d.trades} 笔成交</p>
      <dl className="review-facts">
        <div><dt>新增本金</dt><dd>¥{number(d.added)}</dd></div>
        <div><dt>新增净盈亏</dt><dd>¥{number(d.profit)}</dd></div>
        <div><dt>区间累计收益</dt><dd>{percent(d.return_pct)}</dd></div>
        <div><dt>区间最大回撤</dt><dd>{percent(d.drawdown_pct)}</dd></div>
      </dl>
      <p>续算后资产 <strong>¥{number(t.ending_value)}</strong> · 历史模拟</p>
      <p>原行情截至 {book.through}，{known===d.sessions?"覆盖全部续算日。":
        "其后新增 "+(d.sessions-known)+" 个交易日。"}未做盘前登记。</p>
      <details><summary>核对范围与收益口径</summary>
        <p>从原末日收盘算起。追加本金不计入盈亏。累计收益按单位净值计算，回撤从原末日净值重新计算。数据一致不能证明文件来源或导出时间。</p>
      </details>
    </section>:<p>账本已覆盖最新收盘 {t.end}，尚无后续交易日。</p>}
    {!book.exactRange&&<p>原截止月新增了交易日。原末日已单独复核，图表按月载入时会包含该月新行情。</p>}
    <div className="lab-actions review-actions">
      {book.exactRange&&<button className={d.sessions?"button":"button primary"} type="button" onClick={()=>load(false)}>载入原区间</button>}
      {d.sessions>0&&<button className="button primary" type="button" onClick={()=>load(true)}>续算到最新</button>}
    </div>
  </>;
}

export default function LabReview({data,months,apply}:{
  data:LabData;months:string[];apply:(receipt:Receipt)=>void;
}) {
  const field=useRef<HTMLInputElement>(null);
  const version=useRef(0);
  const [error,show]=useState("");
  const [reading,read]=useState(false);
  const [book,save]=useState<ReviewedBook|null>(null);
  function clear() {
    version.current++;
    save(null); show(""); read(false);
    if (field.current) field.current.value="";
  }
  async function check(file:File) {
    clear();
    if (file.size>4*1024*1024) { show("请选择不超过 4 MB 的完整账本 JSON。"); return; }
    const expected=version.current;
    read(true);
    try {
      const raw=await file.text();
      if (expected!==version.current) return;
      save(reviewBook(data,months,JSON.parse(raw)));
    } catch (err) {
      if (expected===version.current) show(err instanceof BookProblem?err.message:"无法核对。请使用本工作台导出的完整账本 JSON。");
    } finally {
      if (expected===version.current) read(false);
    }
  }
  return <Sheet title="复核账本" icon={<FileCheck2/>} onClose={clear}>
    {close=><div className="review-body">
      {!book&&<p>选择“导出”中的完整账本 JSON。文件只在当前浏览器读取，逐日复算通过后才能载入。文件来源和导出时间需另行核实。</p>}
      <input ref={field} hidden type="file" aria-label="完整账本文件" accept=".json,application/json" onChange={e=>{
        const file=e.target.files?.[0];
        if (file) void check(file);
      }}/>
      <div className="review-source">
        {book&&<span role="status">已在本机复算</span>}
        <button type="button" className={book?"text-btn":"button review-pick"} onClick={()=>field.current?.click()} disabled={reading}>
          <FolderOpen/>{reading?"正在复算…":book?"另选账本":"选择账本文件"}</button>
      </div>
      {error&&<div role="alert" className="warning">{error}</div>}
      {book&&<Findings book={book} load={extend=>{
        const {original,params,updated,latest,delta}=book;
        const text=extend?"已复核至 "+original.end+"，续算 "+delta.sessions+" 个交易日，新增净盈亏 "+number(delta.profit)+" 元":
          "已复核并载入 "+original.start+" 至 "+original.end+" 的 "+original.sessions+" 个交易日";
        close();
        apply({params:extend?updated:params,through:latest.end,text});
      }}/>}
    </div>}
  </Sheet>;
}
