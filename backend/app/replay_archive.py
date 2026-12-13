"""Portable, account-free, closed-session data for minute replay and overnight observations."""
from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import zlib

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.archive_io import load_archive, pack, write_exclusive
from app.db.datasets import _compress
from app.db.models import ArchivedLimitUpPool, ArchivedStockMinutes, MarketDataset
from app.db.session import AsyncSessionLocal, engine, init_db
from app.engine.exit_backtest import STOCK_CODE
from app.services.adapters import parse_tencent_minute_session
from app.services.fuyao import SHANGHAI
from app.services.overnight import KEY as OVERNIGHT, prepare

SCHEMA = "zhunban.replay.v1"
BREAK_PREFIX = "limit.break.v1."
LIMIT = 128 * 1024 * 1024


def _require(valid: bool, issue: str) -> None:
    if not valid:
        raise ValueError(issue)


def _day(text: str) -> date:
    day = date.fromisoformat(text)
    _require(day.isoformat() == text and day.weekday() < 5, "交易日期不合法")
    return day


def _pool(source: str, data: list) -> None:
    _require(source in ("fuyao", "eastmoney") and isinstance(data, list), "股票池来源异常")
    codes = set()
    for row in data:
        code = row["c"]
        _require(re.fullmatch("[0-9]{6}", code) and code not in codes
                 and isinstance(row["n"], str) and bool(row["n"].strip()), "股票池代码重复或名称缺失")
        codes.add(code)


def validate(data: dict) -> None:
    _require(set(data) == {"schema", "pools", "tapes", "datasets"} and data["schema"] == SCHEMA, "归档类型不符")
    pools, tapes, datasets = data["pools"], data["tapes"], data["datasets"]
    _require(bool(pools and tapes) or OVERNIGHT in datasets, "缺少可回放的数据")
    now = datetime.now(SHANGHAI)
    today = now.date()
    for d, meta in pools.items():
        _require(_day(d) <= today and set(meta) == {"next", "source", "rows"}, "名单日期或字段异常")
        _require(not meta["next"] or _day(meta["next"]) > _day(d), "后续交易日顺序不符")
        _pool(meta["source"], meta["rows"])
    for d, symbols in tapes.items():
        _require(_day(d) <= today, "分钟行情日期超前")
        for code, lines in symbols.items():
            _require(STOCK_CODE.fullmatch(code) and len(lines) == 243, "股票代码或分钟点数异常")
            tape = parse_tencent_minute_session(lines[0], lines[1:], include_minutes=True)
            _require(tape.prev_close is not None and tape.close_price is not None
                     and list(tape.minute_rows) == lines[1:], f"{d} {code} 分钟行情残缺或重复")
    for key, item in datasets.items():
        if key == OVERNIGHT:
            report, _ = prepare(item)
            _require(_day(report["through"]) <= today, "隔夜行情日期超前")
        else:
            d = item["date"]
            _require(key == BREAK_PREFIX + d and _day(d) <= today, "非短线归档")
            _pool(item["source"], item["rows"])
            _require(all(r["broken"] is True for r in item["rows"]), "炸板标记不一致")


def _datasets():
    return or_(MarketDataset.key == OVERNIGHT, MarketDataset.key.startswith(BREAK_PREFIX))


async def read() -> dict:
    async with AsyncSessionLocal() as db:
        pools = {str(r.trade_date): {"next": str(r.next_trade_date) if r.next_trade_date else None,
                                     "source": r.source, "rows": json.loads(r.rows_json)}
                 for r in await db.scalars(select(ArchivedLimitUpPool))}
        tapes: dict[str, dict] = {}
        for r in await db.scalars(select(ArchivedStockMinutes)):
            tapes.setdefault(str(r.trade_date), {})[r.stock_code] = zlib.decompress(r.minute_data).decode("ascii").splitlines()
        datasets = {r.key: json.loads(zlib.decompress(r.payload))
                    for r in await db.scalars(select(MarketDataset).where(_datasets()))}
    return {"schema": SCHEMA, "pools": pools, "tapes": tapes, "datasets": datasets}


async def restore(data: dict) -> None:
    await init_db()
    async with AsyncSessionLocal.begin() as db:
        if (await db.scalar(select(ArchivedLimitUpPool.trade_date).limit(1))
                or await db.scalar(select(ArchivedStockMinutes.trade_date).limit(1))
                or await db.scalar(select(MarketDataset.key).where(_datasets()).limit(1))):
            raise ValueError("目标数据库已有短线行情，拒绝覆盖")
        for d, pool in data["pools"].items():
            db.add(ArchivedLimitUpPool(trade_date=_day(d), next_trade_date=_day(pool["next"]) if pool["next"] else None,
                                       source=pool["source"], rows_json=json.dumps(pool["rows"], ensure_ascii=False)))
        for d, symbols in data["tapes"].items():
            for code, lines in symbols.items():
                db.add(ArchivedStockMinutes(trade_date=_day(d), stock_code=code,
                                           minute_data=zlib.compress("\n".join(lines).encode("ascii"))))
        for key, item in data["datasets"].items():
            db.add(MarketDataset(key=key, payload=_compress(item), updated_at=datetime.now(timezone.utc).replace(tzinfo=None)))


async def main() -> None:
    parser = argparse.ArgumentParser(description="只迁移短线行情及隔夜观察，不导出自选、账户、交易或消息")
    parser.add_argument("action", choices=["export", "check", "import"])
    parser.add_argument("file", type=Path)
    parser.add_argument("--sha256", help="导入时必须提供可信的导出摘要")
    args = parser.parse_args()
    try:
        if args.action == "export":
            data = await read()
            validate(data)
            payload = pack(data, LIMIT)
            write_exclusive(args.file, payload)
        else:
            payload, data = load_archive(args.file, args.sha256, require_pin=args.action == "import", limit=LIMIT)
            validate(data)
            if args.action == "import":
                await restore(data)
        print(json.dumps({"operation": args.action, "file": str(args.file), "sha256": sha256(payload).hexdigest(),
                          "pool_days": sorted(data["pools"]), "minute_days": sorted(data["tapes"]),
                          "tapes": sum(len(day) for day in data["tapes"].values()),
                          "overnight_sessions": len(data["datasets"].get(OVERNIGHT, {}).get("sessions", []))},
                         ensure_ascii=False, indent=2))
    except (KeyError, TypeError, ValueError, OSError, UnicodeError, EOFError, zlib.error) as exc:
        parser.error(str(exc))
    except IntegrityError:
        parser.error("已存在冲突记录，整批导入已回滚")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
