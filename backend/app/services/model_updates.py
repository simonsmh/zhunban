"""Optional alerts derived from verified, time-stamped observations. Never trigger a trade."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from app.engine.annual import STRATEGIES
from app.engine.rules import RuleSignal
from app.services.fuyao import SHANGHAI


def model_updates(report: dict | None) -> list[tuple[RuleSignal, datetime]]:
    if not report or report.get("forward_warning") or not (state := report.get("forward")):
        return []
    if state["through"] != report["as_of"] or state["data_hash"] != report["hash"]:
        return []
    now = datetime.now(SHANGHAI)
    day = now.date().isoformat()
    events = []

    def add(key: str, title: str, body: str, footer: str, until: datetime, target: str = "forward"):
        if now >= until:
            return
        events.append((RuleSignal(
            level="RESEARCH", stock_code=None, stock_name=None,
            title=title, body=body, source_footer=footer, target_url=f"/research#{target}",
            signal_type="RESEARCH", event_key=f"research:{key}", important=False,
        ), until.astimezone(timezone.utc).replace(tzinfo=None)))

    plans = report.get("plans") or []
    if plans:
        plan = plans[-1]
        session = plan["session"]
        deadline = datetime.combine(date.fromisoformat(session), time(9, 15), SHANGHAI)
        if (plan["signal"] == state["through"] and set(plan["weights"]) == set(STRATEGIES)
                and datetime.fromisoformat(plan["recorded_at"]) <= now < deadline):
            cash = [STRATEGIES[name] for name, w in plan["weights"].items() if sum(w.values()) < .99999]
            detail = "、".join(cash) + "含现金目标。" if cash else "各模型均已分配目标权重。"
            add("plan:" + plan["hash"], f"{session} 盘前模拟目标已登记",
                f"基于 {plan['signal']} 收盘，已保存 {len(STRATEGIES)} 组配置。{detail}点击核对比例与登记时间。",
                "年化研究 · 模拟配置", deadline)
        openings = report.get("openings") or []
        if (session == day and openings and openings[-1]["session"] == session
                and openings[-1]["target_hash"] == plan["hash"]):
            opening = openings[-1]
            stamp = datetime.fromisoformat(opening["observed_at"]).astimezone(SHANGHAI)
            if stamp <= now:
                add("open:" + opening["hash"], f"{session} 开盘价双源核对通过",
                    f"{len(opening['quotes'])} 只 ETF 的同花顺与腾讯开盘价均吻合。收盘后再核算模拟仓位和净值。",
                    f"年化研究 · {stamp:%H:%M} 核对", stamp + timedelta(minutes=10))
    pair = report.get("paired")
    if pair and not report.get("paired_warning") and day in pair["misses"]:
        stamp = datetime.fromisoformat(pair["misses"][day]).astimezone(SHANGHAI)
        if stamp <= now:
            add("paired-miss:" + pair["plan"]["hash"] + ":" + day, f"{day} 跨市场模拟跳过标普 ETF 调仓",
                "09:45 前未核实 513500 的双源开盘价。可能涉及延迟复牌或行情缺失，仅保留原份额或现金。请对照原始公告。",
                "年化研究 · 开盘核验缺失", datetime.combine(now.date(), time(10, 15), SHANGHAI), "paired")
    runs = state["runs"]
    if (day == state["through"] and now.time() >= time(15) and state["sessions"]
            and set(runs) == set(STRATEGIES) and all(r["end"] == day for r in runs.values())):
        summary = "，".join(f"{label} {runs[key]['return_pct']:+.2f}%" for key, label in STRATEGIES.items())
        add("close:" + state["data_hash"], f"{day} 模拟收盘简报",
            f"登记后 {state['sessions']} 个交易日，扣费累计收益为{summary}。",
            "年化研究 · 模拟累计收益", datetime.combine(now.date() + timedelta(days=1), time(), SHANGHAI))
    return events
