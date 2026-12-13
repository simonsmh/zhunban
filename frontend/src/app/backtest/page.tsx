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
      <Heading title="涨停回测" subtitle={tab === "minute" ? "模拟触板买入，对比次日离场规则" : "收盘封板与炸板的后续表现"}>
        <Segments items={tabs} value={tab} set={setTab} label="研究类型" />
      </Heading>
      <div hidden={tab !== "minute"}>
        <LimitUpBacktest />
      </div>
      <Overnight visible={tab === "overnight"} />
    </div>
  );
}
