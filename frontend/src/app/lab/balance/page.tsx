import type { Metadata } from "next";
import { Suspense } from "react";
import BalanceStudy from "./BalanceStudy";

export const metadata: Metadata = {
  title: "股债金试验 · 准板",
  description: "固定股票目标 40%，比较沪深、标普、纳指和恒生的不同搭配，核对黄金与国债比例对回撤的影响。历史模拟截至 2026-12-14。",
};

export default function Page() {
  return <Suspense fallback={<p role="status">正在读取股债金试验…</p>}>
    <BalanceStudy />
  </Suspense>;
}
