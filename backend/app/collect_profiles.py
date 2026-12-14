"""Recheck tracking targets and annual fee schedules from dated, public fund profiles.

Write a separate review directory. A scheduled market refresh never changes the recorded
fee assumptions, groups or registered research universe.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime
from html import unescape
import json
from pathlib import Path
import re

import httpx

from app.archive_io import write_csv, write_exclusive
from app.services.adapters import DEFAULT_HEADERS
from app.services.etf_board import FUNDS, HK, retired_since
from app.services.fuyao import SHANGHAI


def parse(symbol: str, page: str) -> dict:
    text = " ".join(unescape(re.sub(r"<[^>]*>", " ", page)).split())
    text = text[text.index("基金全称 "):]

    def field(start: str, stop: str) -> str:
        value = text.split(start + " ", 1)[1].split(" " + stop, 1)[0].strip()
        if not 0 < len(value) < 180 or value[0] in "=\\+-@":
            raise ValueError(f"{symbol} 无法核对 {start}")
        return value

    def fee(start: str, stop: str) -> float:
        rate = re.fullmatch(r"(\d+(?:\.\d+)?)%\s*（每年）", field(start, stop))
        if not rate or not 0 <= float(rate[1]) <= 10:
            raise ValueError(f"{symbol} 年费率格式有变")
        return float(rate[1])

    name = field("基金简称", "基金代码")
    fund = FUNDS[symbol]
    if (not field("基金代码", "基金类型").startswith(symbol[:6] + "（")
            or name not in (fund["name"], fund.get("profile_name"))):
        raise ValueError(f"{symbol} 目录名称或代码不一致，请复核")
    target = field("跟踪标的", "◆")
    if fund.get("family") == "港股":
        # Some profiles omit the currency or use a stale suffix. Only accept
        # reviewed names for this exact exchange benchmark, never fuzzy matches.
        index = HK["benchmarks"][fund["group"]]
        if target != index["target"] and target not in index.get("profile_targets", ()):
            raise ValueError(f"{symbol} 跟踪标的有变，请复核")
        target = index["target"]
    size = re.fullmatch(r"([\d.,]+)亿元\s*（截止至：(\d{4}年\d{2}月\d{2}日)）", field("净资产规模", "份额规模"))
    if not size:
        raise ValueError(f"{symbol} 无法核对规模")
    return {
        "name": fund["name"], "group": fund["group"], "target": target,
        "management": fee("管理费率", "托管费率"), "custody": fee("托管费率", "销售服务费率"),
        "assets_yi": float(size[1].replace(",", "")), "size_date": datetime.strptime(size[2], "%Y年%m月%d日").date().isoformat(),
    }


def url(symbol: str) -> str:
    return f"https://fundf10.eastmoney.com/jbgk_{symbol[:6]}.html"


def save(items: dict, output: Path, observed: date) -> None:
    if set(items) != set(FUNDS):
        raise ValueError("部分资料缺失，不覆盖原版")
    day = observed.isoformat()
    rows = [["代码", "简称", "分组", "跟踪标的", "管理年费率(%)", "托管年费率(%)", "两项合计(%)",
             "净资产(亿元)", "规模日", "核对日", "目录状态", "公开资料"]]
    targets = {}
    for code, row in sorted(items.items()):
        if targets.setdefault(row["group"], row["target"]) != row["target"]:
            raise ValueError(f"{row['group']} 跟踪标的不同，不可直接对比")
        if row["size_date"] > day:
            raise ValueError("规模日期在核对日之后")
        rows.append([code, row["name"], row["group"], row["target"], row["management"], row["custody"],
                     round(row["management"] + row["custody"], 4), row["assets_yi"], row["size_date"], day,
                     "停牌清算" if retired_since(code, day) else "收录", url(code)])
    output.mkdir(parents=True, exist_ok=False)
    fields = json.dumps({"as_of": day, "items": items}, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
    write_exclusive(output / "etf_profiles.json", (fields + "\n").encode())
    write_csv(output / "profiles.csv", rows)


async def main(output: Path) -> None:
    items = {}
    queue = list(FUNDS)
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=15) as client:
        async def collect() -> None:
            while queue:
                symbol = queue.pop()
                response = await client.get(url(symbol))
                response.raise_for_status()
                items[symbol] = parse(symbol, response.text)

        await asyncio.gather(collect(), collect())
    save(items, output, datetime.now(SHANGHAI).date())
    print(f"已核对 {len(items)} 只基金，检查变动后再替换内置资料。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="核对 ETF 目录、跟踪标的、年费率和定期规模")
    parser.add_argument("--output", type=Path, required=True, help="新建目录")
    asyncio.run(main(parser.parse_args().output))
