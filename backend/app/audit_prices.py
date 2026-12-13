"""Compare archived unadjusted ETF quotes with Tencent and Sina, without changing the archive."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path

import httpx

from app.archive_io import load_archive, pack, write_csv, write_exclusive
from app.audit_research import truncate
from app.db.datasets import read_dataset
from app.db.session import engine
from app.engine.annual import PERIODS, STRATEGIES, SYMBOLS, Panel, replay
from app.services.adapters import DEFAULT_HEADERS, to_tencent_symbol
from app.services.research import DATA_KEY
from app.services.research_data import WARMUP, data_digest

LIMIT = 16 * 1024 * 1024
SCHEMA = "zhunban.price-check.v1"
LABELS = {"full": "全区间", "early": "2014–2016", "development": "2017–2022",
          "since2017": "2017 至今", "validation": "2023 至今"}


def _save(bars: dict, day: str, opening: str, close: str) -> None:
    prices = [float(opening), float(close)]
    if (date.fromisoformat(day).isoformat() != day or day in bars
            or not all(math.isfinite(x) and x > 0 for x in prices)):
        raise ValueError("行情中出现重复日期、无效价格或无效日期")
    bars[day] = prices


async def _tencent(client: httpx.AsyncClient, code: str, end: str) -> dict:
    # Request calendar chunks short enough to stay below the provider's 640-row limit.
    bars = {}
    for year in range(WARMUP.year, date.fromisoformat(end).year + 1, 2):
        first = max(f"{year}-01-01", WARMUP.isoformat())
        last = min(f"{year + 1}-12-31", end)
        response = await client.get("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                                    params={"param": f"{code},day,{first},{last},640,"})
        response.raise_for_status()
        for row in response.json()["data"][code]["day"]:
            if not first <= row[0] <= last:
                raise ValueError(f"腾讯 {code} 日期范围错误")
            _save(bars, row[0], row[1], row[2])
    return bars


async def _sina(client: httpx.AsyncClient, code: str, end: str) -> dict:
    response = await client.get(
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
        params={"symbol": code, "scale": 240, "ma": "no", "datalen": 4000},
    )
    response.raise_for_status()
    bars = {}
    for row in response.json():
        if WARMUP.isoformat() <= row["day"] <= end:
            _save(bars, row["day"], row["open"], row["close"])
    return bars


def _validate_cache(cache: dict, raw: dict) -> dict:
    if (set(cache) != {"schema", "base_hash", "end", "sources"} or cache["schema"] != SCHEMA
            or cache["end"] > raw["end"] or set(cache["sources"]) != {"腾讯", "新浪"}):
        raise ValueError("价格对照包格式不匹配或日期超前")
    baseline = truncate(raw, cache["end"])
    if cache["base_hash"] != baseline["hash"]:
        raise ValueError("原始研究行情摘要不一致")
    for assets in cache["sources"].values():
        if set(assets) != set(SYMBOLS):
            raise ValueError("来源清单不一致")
        for symbol, bars in assets.items():
            checked = {}
            for day, prices in bars.items():
                if not isinstance(prices, list) or any(type(x) not in (float, int) for x in prices):
                    raise ValueError(f"{symbol} 价格格式错误")
                _save(checked, day, *prices)
    return baseline


async def audit(destination: Path | None, archive: Path | None, pin: str | None) -> dict:
    raw = await read_dataset(DATA_KEY)
    if not raw:
        raise ValueError("需要已核对的 ETF 研究归档")
    cache = {}
    if archive is not None:
        _, cache = load_archive(archive, pin, require_pin=True, limit=LIMIT)
        raw = _validate_cache(cache, raw)
    panels = {"东方财富": Panel(raw)}
    alternatives: dict[str, dict] = {"腾讯": {}, "新浪": {}}
    counts: Counter[str] = Counter()
    differences = [["基金", "日期", "东财开盘", "东财收盘", "腾讯开盘", "腾讯收盘", "新浪开盘", "新浪收盘", "核对结果"]]
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=15) as client:
        for symbol in SYMBOLS:
            asset = raw["assets"][symbol]
            code = to_tencent_symbol(symbol)
            if cache:
                qq, sina = (cache["sources"][k][symbol] for k in ("腾讯", "新浪"))
            else:
                qq, sina = await asyncio.gather(_tencent(client, code, raw["end"]), _sina(client, code, raw["end"]))
            for name, bars in (("腾讯", qq), ("新浪", sina)):
                mismatch = set(bars) ^ set(asset["bars"])
                if mismatch:
                    raise ValueError(f"{name} {symbol} 与归档交易日不同，共 {len(mismatch)} 天，首日 {min(mismatch)}")
                alternatives[name][symbol] = {**asset, "bars": bars}
            for day, pair in asset["bars"].items():
                q, s = qq[day], sina[day]
                if pair == q == s:
                    counts["全部一致"] += 1
                    continue
                kind = ("腾讯与新浪一致" if q == s else "东财与新浪一致" if pair == s else
                        "东财与腾讯一致" if pair == q else "三方有别")
                counts[kind] += 1
                differences.append([symbol, day, *pair, *q, *s, kind])
    for name, assets in alternatives.items():
        panels[name] = Panel({**raw, "assets": assets, "hash": data_digest(assets)})
    rows = [["区间", "开始日", "结束日", "策略", "开收盘价来源", "年化(%)", "最大回撤(%)", "期末资产(元)",
             "年化相对东财(百分点)", "回撤相对东财(百分点)", "净值最大绝对偏差(百分点)", "与东财成交一致"]]
    delta = []
    for period in PERIODS:
        for rule in STRATEGIES:
            base = replay(panels["东方财富"], rule, period)
            for name, panel in panels.items():
                run = base if name == "东方财富" else replay(panel, rule, period)
                change = round(run["annual_pct"] - base["annual_pct"], 4)
                drawdown = round(run["drawdown_pct"] - base["drawdown_pct"], 4)
                distance = round(max(abs(a[1] - b[1]) for a, b in zip(run["curve"], base["curve"], strict=True)) * 100, 5)
                same = base["executions"] == run["executions"]
                rows.append([LABELS[period], run["start"], run["end"], run["label"], name, run["annual_pct"],
                             run["drawdown_pct"], run["ending_value"], change, drawdown, distance, "一致" if same else "不同"])
                if name != "东方财富":
                    delta.append((abs(change), abs(drawdown), distance, same))
    prices = {k: {s: a["bars"] for s, a in assets.items()} for k, assets in alternatives.items()}
    payload = pack({"schema": SCHEMA, "base_hash": raw["hash"], "end": raw["end"], "sources": prices}, LIMIT)
    if destination is not None:
        destination.mkdir(parents=True, exist_ok=False, mode=0o700)
        write_csv(destination / "ETF三源逐日价差.csv", differences[:1] + sorted(differences[1:], key=lambda row: row[1]))
        write_csv(destination / "ETF三源年化敏感性.csv", rows)
        write_exclusive(destination / "quotes.json.gz", payload)
    return {"as_of": raw["end"], "base_hash": raw["hash"], "quotes_sha256": sha256(payload).hexdigest(),
            "pairs": counts.total(), "counts": counts,
            "different_days": len({row[1] for row in differences[1:]}), "comparisons": len(delta),
            "identical_executions": sum(x[3] for x in delta), "max_annual_pp": max(x[0] for x in delta),
            "max_drawdown_pp": max(x[1] for x in delta), "max_nav_pp": max(x[2] for x in delta)}


async def main() -> None:
    parser = argparse.ArgumentParser(description="用腾讯和新浪不复权行情交叉核验研究日线和实际回放差异")
    parser.add_argument("--output", type=Path, help="导出明细的新目录，已存在时拒绝覆盖")
    parser.add_argument("--prices", type=Path, help="改用已核验的两家备源价格包，不请求行情接口")
    parser.add_argument("--sha256", help="价格包的完整 SHA-256，与 --prices 一同提供")
    args = parser.parse_args()
    try:
        print(json.dumps(await audit(args.output, args.prices, args.sha256), ensure_ascii=False, indent=2))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, EOFError, httpx.HTTPError, OSError) as exc:
        raise SystemExit(f"三源核验未完成，归档不变。{exc}") from exc
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
