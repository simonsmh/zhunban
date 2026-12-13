from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import WatchThresholds
from app.db.models import EtfWatch
from app.db.session import get_db
from app.services.etf_board import FUNDS, etf_board, retired_since
from app.services.fuyao import SHANGHAI
from app.services.research import research
from app.services.lab import lab
from app.services.overnight import overnight
from app.engine.overnight import LABELS

router = APIRouter(prefix="/api")


@router.get("/etfs")
async def etfs() -> dict:
    return etf_board.view()


def _symbol(raw: str) -> str:
    code = raw.upper()
    if code not in FUNDS:
        raise HTTPException(404, "未收录此 ETF")
    return code


@router.get("/etfs/charts/batch")
async def all_charts(request: Request) -> Response:
    packed = etf_board.chart_pack
    if not packed:
        raise HTTPException(503, "日线正在更新，请按基金单独查看")
    tag = f'W/"{packed.version}"'
    headers = {"ETag": tag, "Vary": "Accept-Encoding"}
    if tag in {v.strip() for v in request.headers.get("if-none-match", "").split(",")}:
        return Response(status_code=304, headers=headers)
    return Response(packed.payload, media_type="application/json", headers=headers)


@router.get("/etfs/{symbol}")
async def chart(symbol: str) -> dict:
    return etf_board.chart(_symbol(symbol))


@router.get("/etf-watch")
async def watches(db: AsyncSession = Depends(get_db)) -> dict:
    rows = (await db.scalars(select(EtfWatch).order_by(EtfWatch.id))).all()
    return {"items": [{"symbol": r.symbol, "move_pct": r.move_pct, "volume_ratio": r.volume_ratio} for r in rows]}


@router.put("/etf-watch/{symbol}")
async def save_watch(symbol: str, body: WatchThresholds, db: AsyncSession = Depends(get_db)) -> dict:
    code = _symbol(symbol)
    if retired_since(code, datetime.now(SHANGHAI).date().isoformat()):
        raise HTTPException(409, "基金停牌并进入清算，无法设置交易提醒")
    item = await db.scalar(select(EtfWatch).where(EtfWatch.symbol == code))
    if not item:
        item = EtfWatch(symbol=code)
        db.add(item)
    item.move_pct = body.move_pct
    item.volume_ratio = body.volume_ratio
    try:
        await db.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "自选已更新，请刷新后重试") from exc
    return {"symbol": code, **body.model_dump()}


@router.delete("/etf-watch/{symbol}")
async def remove_watch(symbol: str, db: AsyncSession = Depends(get_db)) -> dict:
    item = await db.scalar(select(EtfWatch).where(EtfWatch.symbol == _symbol(symbol)))
    if item:
        await db.delete(item)
        await db.commit()
    return {"deleted": symbol}


@router.get("/research/lab")
async def read_lab(request: Request) -> Response:
    headers = {"ETag": lab.etag}
    if request.headers.get("if-none-match") == lab.etag:
        return Response(status_code=304, headers=headers)
    return Response(lab.body, media_type="application/json", headers=headers)


@router.get("/research")
async def read_research(request: Request, view: Literal["full", "screen"] = "full") -> Response:
    # Route authorization always runs before validation, even for an unchanged private report.
    expected = etf_board.archive.get("board", {}).get("date")
    etag = research.etag(expected, view)
    headers = {"ETag": etag, "Vary": "Accept-Encoding"}
    if etag in {v.strip() for v in request.headers.get("if-none-match", "").split(",")}:
        return Response(status_code=304, headers=headers)
    return Response(research.response(expected, view), media_type="application/json", headers=headers)


Rule = Literal["momentum", "trend", "balanced", "defensive", "hive", "benchmark"]
Period = Literal["full", "validation", "development", "early", "since2017"]


def _csv(buffer: io.StringIO, filename: str) -> Response:
    return Response("\ufeff" + buffer.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


@router.get("/research/entries")
async def entries(period: Period, rule: Rule, months: Literal["12", "24", "36"]) -> Response:
    report = research.report
    if not report:
        raise HTTPException(503, "回测数据尚未就绪")
    run = report["periods"][period]["runs"][rule]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["策略", "起始资金", "持有月数", "入场交易日", "期末交易日", "交易日数", "累计收益(%)",
                     "最大回撤(%)", "沪深300持有收益(%)", "沪深300持有回撤(%)", "超额(百分点)"])
    for entry in report["entries"]["windows"][months]:
        if entry["start"] < run["start"] or entry["end"] > run["end"]:
            continue
        selected, base = entry["runs"][rule], entry["runs"]["benchmark"]
        writer.writerow([run["label"], report["capital"], months, entry["start"], entry["end"], entry["days"],
                         selected["return_pct"], selected["drawdown_pct"], base["return_pct"], base["drawdown_pct"],
                         round(selected["return_pct"] - base["return_pct"], 4)])
    return _csv(buffer, f"{rule}-{period}-{months}m-{run['end']}")


@router.get("/research/ledger")
async def ledger(period: Literal["full", "validation", "development", "early", "since2017", "forward"], rule: Rule) -> Response:
    if not research.report:
        raise HTTPException(503, "回测数据尚未就绪")
    series = research.report.get("forward") if period == "forward" else research.report["periods"][period]
    if not series or not series["runs"]:
        raise HTTPException(404, "登记后还没有新的收盘数据")
    run = series["runs"][rule]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["信号日", "开盘日", "基金代码", "方向", "份额", "开盘价", "含滑点成交价", "佣金", "当日调仓后现金"])
    for order in run["executions"]:
        for trade in order["trades"]:
            writer.writerow([order["signal"], order["date"], trade["symbol"], "买入" if trade["units"] > 0 else "卖出",
                             abs(trade["units"]), trade["open"], trade["fill"], trade["commission"], order["cash"]])
    return _csv(buffer, f"{rule}-{period}-{run['end']}")


@router.get("/backtests/overnight")
async def overnight_report() -> dict:
    return {"report": overnight.report, "error": overnight.error,
            "expected": etf_board.archive.get("board", {}).get("date")}


@router.get("/backtests/overnight/ledger")
def overnight_ledger(days: int, version: str) -> Response:
    # Take a consistent pair under the publication check. Never download rows for a newer window.
    report = overnight.report
    observations = overnight.observations
    if not report or report is not overnight.report or version != report["hash"]:
        raise HTTPException(409, "行情已更新，请刷新后导出")
    if str(days) not in report["windows"]:
        raise HTTPException(422, "观察窗口不可用")
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["信号日", "次日", "第三日", "证券", "名称", "名单", "前收", "涨停价", "信号日收盘",
                     "次日开盘", "次日开盘状态", "次日收盘", "第三日开盘", "第三日开盘状态",
                     "收盘至次日开盘(%)", "次日开盘至第三日开盘(%)", "隔夜排除原因", "后续排除原因"])
    limits = {-1: "跌停", 0: "区间内", 1: "涨停"}
    for item, rows in observations[-days:]:
        for r in rows:
            name = r["name"].strip()
            if name.startswith(("=", "+", "-", "@")):
                name = "'" + name
            writer.writerow([*item["days"][1:], r["symbol"], name, "封板" if r["sealed"] else "炸板",
                             r.get("previous_close"), r.get("limit"), r.get("close"), r.get("next_open"),
                             limits.get(r.get("next_limit")), r.get("next_close"), r.get("following_open"),
                             limits.get(r.get("following_limit")), r.get("gap"), r.get("follow"),
                             LABELS.get(r.get("skip")), LABELS.get(r.get("follow_skip"))])
    return _csv(buffer, f"overnight-{days}d-{report['through']}")
