import { LimitUpBacktest } from "@/components/LimitUpBacktest";

export default function BacktestPage() {
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-extrabold tracking-tight text-slate-900">回测策略</h1>
        <p className="mt-1 text-xs text-slate-500">以历史涨停标的检验下一交易日的离场策略。</p>
      </div>
      <LimitUpBacktest />
    </div>
  );
}
