"use client";

import { Heading, Segments } from "@/components/Investing";
import { LimitUpBacktest } from "@/components/LimitUpBacktest";
import Overnight from "@/components/Overnight";
import { useView } from "@/lib/resource";

const tabs = [["minute", "分钟离场"], ["overnight", "隔夜表现"]] as const;

export default function BacktestPage() {
  const [tab, setTab] = useView<"minute" | "overnight">("replay-mode", "minute");
  return (
    <div className="short-work replay-pane">
      <Heading title="涨停回测" subtitle={tab === "minute" ? "按真实分钟行情对比次日离场规则" : "收盘封板与炸板的后续表现"}>
        <Segments items={tabs} value={tab} set={setTab} label="研究类型" />
      </Heading>
      <div hidden={tab !== "minute"}>
        <LimitUpBacktest />
        <p className="footnote replay-method">使用沪深主板分钟行情模拟成交，扣除佣金、过户费和印花税。每笔资金可能重叠，结果按买入金额加权，不外推年化收益。</p>
      </div>
      <Overnight visible={tab === "overnight"} />
    </div>
  );
}
