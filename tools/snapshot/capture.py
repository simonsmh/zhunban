"""Capture a read-only market snapshot from a local, trusted Zhunban instance.

Public routes run in a new anonymous client. Optional short research runs in a
second session and exports only the default market-wide retrospective, never
personal holdings, custom backtests, watchlists or notification subscriptions.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import httpx

REPO = Path(__file__).resolve().parents[2]
# Explicit names only. Do not collect arbitrary files from report or account directories.
STUDIES = {
    "cross": ("archive", "diversification", "跨市场分散", {
        "summary": "费用与行情来源对照", "executions": "逐笔对账", "quotes": "513500价差",
        "curves": "每日净值", "entries": "逐月建仓",
    }),
    "peer": ("peer", "replication", "标普500同指数复核", {
        "summary": "费用与期末净值", "transactions": "逐笔成交", "curves": "每日净值",
        "notices": "停复牌与上市依据", "selection": "纳入排除清单",
    }),
    "execution": ("execution", "execution", "跨市场执行与公告", {
        "summary": "费用与回撤", "trades": "逐笔成交", "daily": "每日净值和标普份额",
        "windows": "调仓前警示窗口", "notices": "溢价提示公告目录",
    }),
    "capital": ("capital", "capital", "本金与调仓", {"summary": "年化与成交占比", "trades": "逐笔成交"}),
}


def check(value: object, reason: str) -> None:
    if not value:
        raise ValueError(reason)


def csv_rows(text: str, *, expected: int | None = None) -> int:
    rows = csv.reader(StringIO(text))
    first = next(rows)
    check(len(first) >= 2, "下载内容缺少 CSV 表头")
    count = 0
    for row in rows:
        check(len(row) == len(first), "CSV 列数不符")
        count += 1
    if expected is None:
        check(count, "明细为空")
    else:
        check(count == expected, "明细数量与报告不符")
    return count


def public(client: httpx.Client, routes: dict, files: dict) -> None:
    def get(path: str) -> dict:
        response = client.get(path).raise_for_status()
        routes[path] = response.json()
        return routes[path]

    session = client.get("/api/session?readonly=true").raise_for_status().json()
    routes["/api/session"] = session
    check(session["public_market"] and not any(session[k] for k in ("user", "account", "strategies", "actions")),
          "只允许从具备公开只读行情的匿名会话生成快照")
    market = get("/api/market/overview")
    check(not market["private_account"] and market["indices"] and
          not {"account", "trade_summary", "plan_date"}.intersection(market), "行情未就绪或返回账户字段")
    for index in market["indices"]:
        code = index["code"]
        check(re.fullmatch(r"[0-9]{6}", code), "指数代码异常")
        for period in ("intraday", "day"):
            get(f"/api/market/kline?code={code}&period={period}&is_index=true&limit=90")
    board = get("/api/etfs")
    charts = get("/api/etfs/charts/batch")
    check(charts["version"] and charts["version"] == board["chart_version"], "ETF 图表与列表版本不符，请稍后重试")
    news = get("/api/news")
    check(all(item["priority"] == 2 and item["event_type"] == "CATALYST_NEWS"
              for item in news["items"]), "发现非公开快讯，终止导出")
    report = get("/api/research")["report"]
    check(report and report["periods"], "需要已核验的研究数据")
    lab = get("/api/research/lab")
    check(not lab.get("observation_checking"), "盘前登记仍在核对，完成后再生成离线版")
    book = lab.get("study")
    check(book and book.get("schema") == "zhunban.lab.v1" and book["through"] <= report["as_of"]
          and len(book["entries"]) == len(book["risk"]["models"]["cross"]["records"]),
          "组合回测未就绪，请稍后再试")

    def download(path: str, name: str, expected: int | None = None) -> None:
        content = client.get(path).raise_for_status().content.decode()
        csv_rows(content, expected=expected)
        files[path] = [name + ".csv", content]

    for period, group in report["periods"].items():
        for rule, run in group["runs"].items():
            name = run["label"] + "-" + period
            download(f"/api/research/ledger?period={period}&rule={rule}", name + "-历史成交", run["trades"])
            for months, entries in report["entries"]["windows"].items():
                count = sum(run["start"] <= x["start"] and x["end"] <= run["end"] for x in entries)
                if count:
                    download(f"/api/research/entries?period={period}&rule={rule}&months={months}",
                             name + f"-逐月入场持有{months}月", count)
    for rule, run in (report.get("forward") or {}).get("runs", {}).items():
        download(f"/api/research/ledger?period=forward&rule={rule}", run["label"] + "-登记后成交", run["trades"])
    # A report update during many ledger downloads would mix versions.
    tag = client.get("/api/research").raise_for_status().json()["report"]
    check(report == tag, "提取期间年化报告已更新，请重新导出")
    print(f"公开行情 {market['trade_date']} · ETF {board['date']} {board['slot']} · 年化截至 {report['as_of']}")


def metrics(item: dict) -> dict:
    def select(row: dict) -> dict:
        return {k: row[k] for k in ("net_pnl", "return_pct", "triggered", "valued_at_end")}

    return {"baseline": select(item["baseline"]), "experiment": select(item["experiment"])}


def short(client: httpx.Client, result: dict) -> None:
    workspace = client.get("/api/session").raise_for_status().json()
    check(workspace.get("browser_workspace"), "需从本机公共工作台的全新浏览器环境导出短线")
    try:
        path = "/api/backtests/overnight"
        observations = client.get(path).raise_for_status().json()
        report = observations["report"]
        check(report and report["windows"], "缺少隔夜观察数据")
        result["routes"][path] = observations
        for size in report["windows"]:
            url = path + f"/ledger?days={size}&version={report['hash']}"
            text = client.get(url).raise_for_status().content.decode()
            csv_rows(text)
            result["files"][url] = [f"触板后隔夜表现-{size}日全量.csv", text]

        profile = client.get("/api/portfolio/exit-tracking").raise_for_status().json()
        check(profile["parameters"] == profile["defaults"], "短线导出需使用系统默认退出参数")
        preset = profile["limit_up_defensive_preset"]
        payload = {"source": "limit_up", "experiment": profile["defaults"], "exit_policy": preset["exit_policy"],
                   "limit_up": preset["selection"], "horizon_minutes": preset["horizon_minutes"], "include_timeline": True}
        data = client.post("/api/backtests/exit", json=payload).raise_for_status().json()
        check(data["baseline"]["parameters"] == profile["defaults"], "禁止导出自定义离场规则")
        ledger = client.get("/api/backtests/exit/ledger", params={"timeline_id": data["timeline_id"]})
        text = ledger.raise_for_status().content.decode()
        check(csv_rows(text) == data["comparison"]["samples"], "涨停比较与明细数量不符")
        result["files"]["/api/archive/replay"] = ["短线封板与炸板-逐笔对照.csv", text]
        result["short"] = {
            **metrics(data),
            "comparison": {k: data["comparison"][k] for k in ("start_date", "end_date", "sessions", "samples")},
            "observation_minutes": data["observation_minutes"], "shares": preset["selection"]["shares"],
            "by_close": [{"sealed": g["sealed"], "samples": g["samples"], **metrics(g)} for g in data["by_close"]],
        }
        result["short"]["experiment"]["fixed_exit"] = data["experiment"]["fixed_exit"]
    finally:
        client.cookies.clear()


def studies(folder: Path, result: dict) -> None:
    pins = json.loads(Path(__file__).with_name("studies.sha256.json").read_bytes())
    check(any((folder / group).is_dir() for group in STUDIES), "找不到研究目录")
    for group, (prefix, source, label, names) in STUDIES.items():
        root = folder / group
        if not root.exists():
            continue
        report = (root / (source + ".json")).read_bytes()
        check(report == (REPO / "backend/app/data" / (source + ".json")).read_bytes(),
              f"{group} 报告与当前版本不符")
        comparison = result["routes"]["/api/research"]["report"]["diversification"]
        current = comparison if group == "cross" else (comparison or {}).get(source)
        check(current and all(current.get(k) == v for k, v in json.loads(report).items()), "服务器与本地研究不一致")
        for filename, title in names.items():
            path = root / (filename + ".csv")
            check(not path.is_symlink() and path.stat().st_size < 25_000_000, "只支持直接生成的明细文件")
            raw = path.read_bytes()
            check(sha256(raw).hexdigest() == pins[f"{group}/{path.name}"], f"{group}/{path.name} 明细摘要不符")
            content = raw.decode("utf-8")
            csv_rows(content)
            result["files"][f"/api/{prefix}/{title}"] = [f"{label}-{title}.csv", content]


def main() -> None:
    parser = argparse.ArgumentParser(description="从本机准板匿名行情生成快照源文件")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--include-short", action="store_true", help="包含默认短线回测和隔夜观察")
    parser.add_argument("--studies", type=Path, help="可选。四组离线研究的本机输出根目录")
    args = parser.parse_args()
    check(not args.output.exists(), "输出文件已存在，需更换文件名")
    origin = f"http://127.0.0.1:{args.port}"
    options = dict(base_url=origin, headers={"Origin": origin}, timeout=180, trust_env=False, follow_redirects=False)
    result = {"routes": {}, "files": {}, "asof": datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")}
    with httpx.Client(**options) as client:
        public(client, result["routes"], result["files"])
    if args.include_short:
        with httpx.Client(**options) as client:
            short(client, result)
    if args.studies:
        studies(args.studies, result)
    export = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    check(not re.search(r"web_[0-9a-f]{40}|zhunban_workspace", export) and not re.search(
        r'"(timeline_id|replay_id|session_id|csrf_token|api_key|token|access_hash|account_id|webhook_url)"', export, re.I),
        "快照发现受限字段")
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w", encoding="utf-8") as f:
        f.write(export)
    print(f"已生成 {len(result['routes'])} 个只读响应和 {len(result['files'])} 份明细")


if __name__ == "__main__":
    main()
