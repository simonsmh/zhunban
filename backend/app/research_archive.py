"""Move only the verified, non-account research inputs and the associated registration.

The SHA-256 pin must come from a trusted export. The archive itself is not a signature.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from app.archive_io import load_archive, pack, write_exclusive
from app.audit_research import audit_paired, reconcile, require, truncate
from app.db.datasets import read_datasets, save_datasets
from app.db.session import engine, init_db
from app.engine import ai_shadow, lab, paired
from app.engine.annual import CAPITAL, SYMBOLS, Panel
from app.engine.forward import advance_tracker, check_plans
from app.services.fuyao import SHANGHAI
from app.services import opening_check
from app.services.research import DATA_KEY, LEGACY_TRACK_KEY, PLAN_KEY, TRACK_KEY
from app.services.research_data import DATA_FORMAT, WARMUP, data_digest

SCHEMA = "zhunban.research.v2"
LEGACY_RAW = "research.raw.v1"
KEYS = (DATA_KEY, TRACK_KEY, LEGACY_RAW, LEGACY_TRACK_KEY, PLAN_KEY, opening_check.OPEN_KEY, paired.KEY,
        lab.PRICE_KEY, ai_shadow.KEY, lab.TURNOVER_KEY)
LIMIT = 32 * 1024 * 1024
RAW_FIELDS = {"assets", "checked", "checked_open", "end", "fetched_at", "format", "hash"}
TRACK_FIELDS = {"base_date", "base_hash", "data_hash", "definition", "not_before", "registered_at",
                "runs", "sessions", "through"}


def _day(value: str) -> date:
    day = date.fromisoformat(value)
    require(value == day.isoformat(), "日期格式错误")
    return day


def _stamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    require(stamp.tzinfo is not None and stamp <= datetime.now(SHANGHAI), "缺少时区或时间超前")
    return stamp


def _positive(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value) and value > 0


def _verify_raw(raw: dict, version: int) -> None:
    fields = RAW_FIELDS | {"sina_days"} if version == DATA_FORMAT and "sina_days" in raw else RAW_FIELDS
    require(set(raw) == fields and raw["format"] == version, "原始行情格式不匹配")
    require(set(raw["assets"]) == set(SYMBOLS), "基金范围不同")
    require(set(raw["checked_open"]) <= set(raw["checked"]) <= set(SYMBOLS), "核验来源未知")
    require(raw["hash"] == data_digest(raw["assets"]), "原始数据校验失败")
    if "sina_days" in raw:
        sources = raw["sina_days"]
        require(isinstance(sources, dict) and 0 < len(sources) <= len(SYMBOLS)
                and set(sources) <= set(raw["checked_open"]), "补录基金缺少同花顺开收盘核对")
        for symbol, days in sources.items():
            require(isinstance(days, list) and days and days == sorted(set(days)) and days[-1] == raw["end"]
                    and set(days) <= raw["assets"][symbol]["bars"].keys(), "补录日期与行情不符")
    end = _day(raw["end"])
    require(end <= _stamp(raw["fetched_at"]).astimezone(SHANGHAI).date(), "行情截止日在采集日期之后")
    for symbol, asset in raw["assets"].items():
        require(set(asset) == {"bars", "dividends", "splits"}, "出现非研究数据")
        if version == DATA_FORMAT:
            require(min(asset["bars"]) == WARMUP.isoformat(), f"{symbol} 预热期不完整")
        require(max(asset["bars"]) == raw["end"], f"{symbol} 截止日不同")
        for d, (opening, close) in asset["bars"].items():
            require(_day(d) <= end and _positive(opening) and _positive(close), "日线价格不合法")
        for d, (amount, pay) in asset["dividends"].items():
            require(_day(d) <= end and _day(d) <= _day(pay) and _positive(amount), "分红记录不合法")
        for d, ratio in asset["splits"].items():
            require(_day(d) <= end and _positive(ratio), "折算记录不合法")


def verify(content: dict) -> dict:
    require(set(content) == {"schema", "datasets"} and content["schema"] == SCHEMA, "归档类型不匹配")
    records = content["datasets"]
    required = {DATA_KEY, TRACK_KEY}
    optional = {PLAN_KEY, opening_check.OPEN_KEY, paired.KEY, lab.PRICE_KEY, ai_shadow.KEY, lab.TURNOVER_KEY}
    require(set(records) - optional in (required, required | {LEGACY_RAW, LEGACY_TRACK_KEY}),
            "缺少研究数据或包含非研究项目")
    raw, state = records[DATA_KEY], records[TRACK_KEY]
    _verify_raw(raw, DATA_FORMAT)
    require(set(state) == TRACK_FIELDS and state["base_date"] in raw["assets"][SYMBOLS[0]]["bars"],
            "登记起点不合法")
    registered = _stamp(state["registered_at"])
    require(_day(state["base_date"]) <= registered.astimezone(SHANGHAI).date(), "登记基准日超前")
    Panel(raw)
    # Re-derive the first eligible open and every subsequent fill from the archived source.
    base = truncate(raw, state["base_date"])
    first = advance_tracker(base, None, registered)
    rebuilt = advance_tracker(raw, first, registered)
    require(rebuilt == state, "规则、登记时间、历史净值或成交与归档不一致")
    for run in state["runs"].values():
        reconcile(raw["assets"], run, int(CAPITAL))
    if PLAN_KEY in records:
        plans = records[PLAN_KEY]
        require(set(plans) == {"items"} and isinstance(plans["items"], list), "盘前目标格式不匹配")
        check_plans(raw, state, plans["items"])
    if opening_check.OPEN_KEY in records:
        quotes = records[opening_check.OPEN_KEY]
        require(PLAN_KEY in records and set(quotes) == {"items"} and isinstance(quotes["items"], list),
                "开盘核验记录缺少盘前登记或格式不匹配")
        opening_check.validate(raw, records[PLAN_KEY]["items"], quotes["items"])
    if paired.KEY in records:
        require(PLAN_KEY in records, "跨市场观察缺少原目标")
        audit_paired(raw, records[PLAN_KEY]["items"], records[paired.KEY])
    if lab.PRICE_KEY in records:
        lab.validate_prices(records[lab.PRICE_KEY])
    if lab.TURNOVER_KEY in records:
        require(lab.PRICE_KEY in records and paired.KEY in records, "补充成交额缺少冻结量价或跨市场登记")
        lab.verify_turnover(raw, records[paired.KEY], records[lab.TURNOVER_KEY])
    if ai_shadow.KEY in records:
        require(lab.PRICE_KEY in records and paired.KEY in records, "AI 对照缺少量价或跨市场登记")
        source = {"plans": records[PLAN_KEY]["items"], "forward": state, "paired": records[paired.KEY],
                  "openings": records.get(opening_check.OPEN_KEY, {}).get("items", [])}
        ai_shadow.verify(raw, records[lab.PRICE_KEY], source, records[ai_shadow.KEY])
    if LEGACY_TRACK_KEY in records:
        # This release only superseded an unstarted v1. Never silently migrate an active old series.
        old_raw, old = records[LEGACY_RAW], records[LEGACY_TRACK_KEY]
        _verify_raw(old_raw, 2)
        require(set(old) == TRACK_FIELDS and old["sessions"] == 0 and old["runs"] == {},
                "旧版含观察记录，必须另行核对")
        require(old["through"] == old["base_date"] == old_raw["end"]
                and old["base_hash"] == old["data_hash"] == old_raw["hash"]
                and _stamp(old["registered_at"]) <= registered, "旧版登记与数据不一致")
        require(len(old["definition"]) == 64 and len(bytes.fromhex(old["definition"])) == 32,
                "旧版规则摘要无效")
        _day(old["not_before"])
    return records


def _pack(records: dict) -> bytes:
    content = {"schema": SCHEMA, "datasets": records}
    verify(content)
    return pack(content, LIMIT)


async def run(action: str, path: Path, expected: str | None) -> dict:
    if action == "export":
        records = await read_datasets(KEYS)
        payload = _pack(records)
        write_exclusive(path, payload)
    else:
        payload, content = load_archive(path, expected, require_pin=action == "import", limit=LIMIT)
        records = verify(content)
        if action == "import":
            await init_db()
            require(not await read_datasets(KEYS), "目标数据库已有研究记录，拒绝覆盖")
            try:
                await save_datasets(records, insert_only=True)
            except IntegrityError as exc:
                raise ValueError("研究记录已存在，整批导入已回滚") from exc
    track = records[TRACK_KEY]
    return {"operation": action, "path": str(path), "sha256": sha256(payload).hexdigest(),
            "registered_at": track["registered_at"], "through": track["through"],
            "sessions": track["sessions"], "data_hash": track["data_hash"],
            "definition": track["definition"], "datasets": sorted(records)}


async def main() -> None:
    parser = argparse.ArgumentParser(description="移交年化研究登记和真实行情，不读取账户、持仓或凭据")
    parser.add_argument("action", choices=["export", "check", "import"])
    parser.add_argument("file", type=Path)
    parser.add_argument("--sha256", help="导入必填，使用导出端显示的 SHA-256")
    args = parser.parse_args()
    try:
        result = await run(args.action, args.file, args.sha256)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, TypeError, KeyError, IndexError, OSError, EOFError, OverflowError) as exc:
        parser.error(str(exc))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
