"""Local decimal attribution of two frozen monthly ETF books against archived fills and NAVs."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import defaultdict
from contextlib import contextmanager
import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal as D
import gzip
from hashlib import sha256
from io import BytesIO, StringIO, TextIOWrapper
from itertools import groupby
import json
from pathlib import Path

from app.archive_io import load_archive, write_csv, write_exclusive
from app.audit_research import require
from app.engine.annual import CAPITAL, LOT, PERIODS, Costs, Panel, _frozen_comparison
from app.engine.fixed import ALTERNATIVE, BASE, ETF, HALT, SPLIT_DAY, simulate
from app.services.research import DATA_KEY
from app.study_diversification import CHARGES, CUT, validate
from app.study_execution import COST_LABELS, PERIOD_LABELS

PINS = {
    "research": "88fa976839d8c0356b12634812edb370ae5113da8e6d6c02bb2b33493beb8417",
    "cross": "00d8041033e0f651a28e1886014efacb50639593e86edd1f994b105e2902d609",
    "curves": "52e3dd1e4aa8d2a4a19461fb2914690438eae23dc7192cf9be7688851bfa8408",
    "trades": "cfab0b7315660d2df1df71bd28078f8487c621838ae283114a50b4d2d620b109",
}
PROTOCOL = "db193fafca0c7fbc62439bc6ece47773866b5db2e57cba45b1038343df2bc6d5"
MIXES = {"base": BASE, "cross": ALTERNATIVE}
NAMES = {"base": "原均衡", "cross": "跨市场", "diff": "跨市场减原均衡"}
SYMBOLS = tuple(ALTERNATIVE)
FIELDS = ("overnight", "intraday", "dividend", "commission", "slippage", "gross", "cost", "net")
LABELS = ("隔夜价格", "日内价格", "分红", "佣金", "滑点", "扣费前", "费用", "净损益")
ZERO, CENT = D(0), D("0.01")


def dec(number) -> D:
    return D(str(number))


def readable(row: list) -> list:
    """Keep decimal precision but omit signed zero and scientific notation in exported ledgers."""
    return [format((v or ZERO).normalize(), "f") if isinstance(v, D) else v for v in row]


@dataclass(frozen=True, slots=True)
class Flow:
    overnight: D = ZERO
    intraday: D = ZERO
    dividend: D = ZERO
    commission: D = ZERO
    slippage: D = ZERO

    def __add__(self, other: Flow) -> Flow:
        return Flow(self.overnight + other.overnight, self.intraday + other.intraday,
                    self.dividend + other.dividend, self.commission + other.commission, self.slippage + other.slippage)

    @property
    def gross(self) -> D:
        return self.overnight + self.intraday + self.dividend

    @property
    def cost(self) -> D:
        return self.commission + self.slippage

    @property
    def net(self) -> D:
        return self.gross + self.cost

    def amounts(self) -> tuple[D, ...]:
        return (self.overnight, self.intraday, self.dividend, self.commission, self.slippage,
                self.gross, self.cost, self.net)

    def points(self, initial: D) -> tuple[D, ...]:
        return tuple(100 * value / initial for value in self.amounts())


@dataclass(slots=True)
class Day:
    previous: str
    day: str
    initial: D
    ending: D
    cash: D
    receivable: D
    funds: dict[str, Flow]


def read_rows(path: Path, key: str):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == PINS[key], f"{key} 导出文件摘要不符")
    rows = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""))
    next(rows)
    return rows


def inputs(args: argparse.Namespace) -> tuple:
    _, research = load_archive(args.research, PINS["research"], require_pin=True, limit=8 * 1024 * 1024)
    _, cross = load_archive(args.cross, PINS["cross"], require_pin=True, limit=8 * 1024 * 1024)
    raw = research["datasets"][DATA_KEY]
    panel, prior = Panel(raw), _frozen_comparison(raw)
    require(prior and prior["through"] == cross["through"] == raw["end"] == CUT
            and prior["archive_hash"] == PINS["cross"] and prior["base_hash"] == cross["base_hash"] == raw["hash"],
            "冻结价格、原报告或截止日不符")
    validate(panel, cross)
    assets = {s: panel.assets[s] for s in BASE}
    assets[ETF] = {"bars": {d: row[:2] for d, row in cross["em"].items()},
                   "dividends": {}, "splits": {"2022-03-28": 2}}
    curves, trades = defaultdict(list), defaultdict(list)
    for period, day, *quotes in read_rows(args.curves, "curves"):
        for key, nav in zip((("standard", "base"), ("standard", "cross"), ("stress", "base"), ("stress", "cross")),
                            quotes, strict=True):
            curves[period, *key].append((day, D(nav)))
    for period, fee, mix, signal, day, symbol, units, opening, fill, commission, cash, _, _ in read_rows(args.trades, "trades"):
        charge = {"基准费用": "standard", "压力费用": "stress"}[fee]
        side = {"股债金均衡": "base", "跨市场分散": "cross"}[mix]
        trades[period, charge, side].append((signal, day, symbol, int(units), D(opening), D(fill), D(commission), D(cash)))
    require(set(curves) == set(trades) == {(p, f, s) for p in PERIODS for f in CHARGES for s in MIXES},
            "净值或成交缺少对照组")
    return panel, prior, assets, curves, trades


def match_exports(run: dict, archive: list, trades: list, summary: dict) -> None:
    """Require every original order and all four published daily NAV columns to match."""
    require([(d, dec(nav)) for d, nav in run["curve"]] == archive, "整条模拟净值与历史导出不同")
    orders = [(e["signal"], e["date"], t["symbol"], t["units"], dec(t["open"]), dec(t["fill"]),
               dec(t["commission"]), dec(e["cash"])) for e in run["executions"] for t in e["trades"]]
    require(orders == trades, "模拟成交未逐笔匹配原导出")
    require(all(run[k] == summary[k] for k in ("annual_pct", "return_pct", "drawdown_pct", "trades",
                                              "commission", "slippage", "ending_value"))
            and sum(b["units"] for b in run["blocked"]) == summary["blocked_units"], "原报告与冻结模拟不同")


def execute(key: list, day: str, prev: str, capital: D, positions: dict, basis: dict, prices: dict,
            cash: D, weights: dict, costs: Costs, order: dict | None, blocked: list, tables: dict) -> tuple:
    """Independently size trades from prior capital and comparable closes, then price them."""
    changes = {s: int(capital * dec(weight) // (basis[s] * LOT)) * LOT - positions[s] for s, weight in weights.items()}
    slip_rate, commission_rate = dec(costs.slippage_bp) / 10000, dec(costs.commission_bp) / 10000
    expected, fills = iter(order["trades"] if order else []), {}
    if order:
        require(order["signal"] == prev and order["targets"] == weights, f"{day} 调仓目标或前收日期不符")
    for s in sorted(changes, key=lambda symbol: changes[symbol] > 0):
        units = changes[s]
        if not units:
            continue
        if s == ETF and day in (HALT, SPLIT_DAY):
            blocked.append({"date": day, "units": units})
            continue
        opening, close = prices[s]
        fill = opening * (1 + (slip_rate if units > 0 else -slip_rate))
        if units > 0:
            budget = max(ZERO, min(cash - costs.minimum, cash / (1 + commission_rate)))
            units = min(units, int(budget // (LOT * fill)) * LOT)
        if not units:
            continue
        slip = abs(units) * abs(fill - opening)
        commission = max(dec(costs.minimum), abs(units) * fill * commission_rate)
        trade = next(expected, None)
        require(trade and trade["symbol"] == s and trade["units"] == units and units % LOT == 0
                and dec(trade["open"]) == opening and abs(dec(trade["fill"]) - fill) <= D("0.00000051")
                and abs(dec(trade["commission"]) - commission) <= D("0.005001"), f"{day} {s} 成交或费用不符")
        cash -= units * fill + commission
        require(cash >= 0 and positions[s] + units >= 0, "出现透支或负份额")
        fills[s] = (units, -commission, -slip)
        tables["trades"].append(readable([*key, prev, day, s, positions[s], basis[s], opening, close, changes[s],
                                          units, fill, -commission, -slip, cash, positions[s] + units]))
    require(next(expected, None) is None and (not order or abs(dec(order["cash"]) - cash) <= CENT),
            f"{day} 存在额外成交或现金差异")
    return cash, fills


def account(key: list, days: list, run: dict, archive: list, assets: dict, weights: dict, costs: Costs,
            tables: dict, ledger, checks: dict) -> list[Day]:
    require(days == [r[0] for r in archive] and archive[0][1] == 1, "交易日历或起点净值不符")
    orders = {e["date"]: e for e in run["executions"]}
    require(len(orders) == len(run["executions"]) and set(orders) <= set(days[1:]), "调仓日期重复或越界")
    positions = dict.fromkeys(weights, 0)
    basis = {s: dec(assets[s]["bars"][days[0]][1]) for s in weights}
    cash = capital = peak = dec(CAPITAL)
    drawdown, pending, paths, blocked, total = ZERO, [], [], [], Flow()
    for i, day in enumerate(days[1:], 1):
        prev, original = days[i - 1], positions.copy()
        prices, dividend, raw_prior = {}, {}, {}
        for s, asset in assets.items():
            bar, last = asset["bars"].get(day), asset["bars"].get(prev)
            raw_prior[s] = dec(last[1]) if last else None
            if last:
                require(raw_prior[s] == basis[s], f"{s} {prev} 前收不符")
            else:
                require(s == ETF and prev == SPLIT_DAY and day == "2022-03-30"
                        and basis[s] * 2 == dec(asset["bars"]["2022-03-28"][1]), "复牌估值基准不符")
            if bar:
                prices[s] = (dec(bar[0]), dec(bar[1]))
                require(min(prices[s]) > 0 and prev not in asset["splits"], "日线或份额变更异常")
            else:
                require(s == ETF and day == SPLIT_DAY and asset["splits"].get(prev) == 2,
                        f"{day} 发现未核对的停牌")
                positions[s] *= 2
                basis[s] /= 2
                require(original[s] * raw_prior[s] == positions[s] * basis[s], "折算改变持仓市值")
                tables["events"].append([*key, day, s, "拆分停牌", positions[s], None, "份额翻倍、可比前收减半"])
                checks["split_days"] += 1
            if day in asset["dividends"] and positions[s]:
                amount, pay = asset["dividends"][day]
                income = (positions[s] * dec(amount)).quantize(CENT)
                require(pay >= day and income > 0, "分红日期或金额异常")
                dividend[s] = income
                pending.append((s, income, pay))
                tables["events"].append([*key, day, s, "除息应收", positions[s], income, f"派付日 {pay}"])
                checks["entitlements"] += 1
        for s, amount, pay in pending:
            if pay <= day:
                cash += amount
                tables["events"].append([*key, day, s, "分红到账", positions[s], amount, "由应收转为现金"])
        pending = [(s, amount, pay) for s, amount, pay in pending if pay > day]
        receivable = sum((amount for _, amount, _ in pending), ZERO)
        fills = {}
        if i == 1 or prev[:7] != day[:7]:
            cash, fills = execute(key, day, prev, capital, positions, basis, prices, cash, weights, costs,
                                  orders.get(day), blocked, tables)
        else:
            require(day not in orders, f"{day} 非调仓日发生成交")
        if ETF in positions and day == HALT:
            require(ETF not in fills, "延迟开市基金存在开盘成交")
            tables["events"].append([*key, day, ETF, "开盘停牌", positions[ETF], None, "跳过调仓，延后开盘只划分价格损益"])
            checks["halt_days"] += 1
        funds, ending = {}, cash + receivable
        for s, before in positions.items():
            units, commission, slip = fills.get(s, (0, ZERO, ZERO))
            after = before + units
            opening, closing = prices.get(s, (None, None))
            if opening is None:
                require(not units, "停牌日出现成交")
                mark, overnight, intraday, principal = basis[s], ZERO, ZERO, ZERO
            else:
                mark, principal = closing, units * opening
                overnight = before * (opening - basis[s])
                intraday = after * (closing - opening)
            require(overnight + intraday == after * mark - before * basis[s] - principal,
                    f"{day} {s} 两段价格损益与市值变动不符")
            flow = funds[s] = Flow(overnight, intraday, dividend.get(s, ZERO), commission, slip)
            ledger.writerow(readable([*key, prev, day, s, original[s], raw_prior[s], before, basis[s], opening, closing,
                                      units, after, mark, *flow.amounts(), *(round(v, 10) for v in flow.points(capital))]))
            ending += after * mark
            positions[s], basis[s] = after, mark
        daily = sum(funds.values(), Flow())
        require(ending - capital == daily.net and ending > 0, f"{day} 组合损益未对平")
        gap = abs(ending - dec(CAPITAL) * archive[i][1])
        require(gap <= D("0.01001"), f"{day} 净值差异超过展示精度")
        checks["max_rounding_yuan"] = max(checks["max_rounding_yuan"], float(gap))
        paths.append(Day(prev, day, capital, ending, cash, receivable, funds))
        total += daily
        capital, peak = ending, max(peak, ending)
        drawdown = min(drawdown, capital / peak - 1)
    require(positions == {s: run["positions"].get(s, 0) for s in weights} and blocked == run["blocked"],
            "持仓或停牌跳过份额不符")
    for field, value in (("cash", cash), ("receivable", receivable), ("ending_value", capital),
                         ("dividends", total.dividend), ("commission", -total.commission), ("slippage", -total.slippage)):
        require(abs(value - dec(run[field])) <= CENT, f"独立十进制核算与 {field} 不符")
    elapsed = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days
    annual = 100 * ((capital / dec(CAPITAL)) ** (D("365.2425") / elapsed) - 1)
    require(abs(100 * drawdown - dec(run["drawdown_pct"])) < D("0.000051")
            and abs(annual - dec(run["annual_pct"])) < D("0.000051"), "整段回撤或年化不符")
    checks["books"] += 1
    checks["days"] += len(paths)
    checks["fund_days"] += len(paths) * len(weights)
    checks["trades"] += run["trades"]
    checks["navs"] += len(archive)
    return paths


def subtract(cross: tuple, base: tuple) -> tuple:
    return tuple(b - a for b, a in zip(cross, base, strict=True))


def number(value: D, precision: int = 8) -> float:
    return float(round(value, precision) or 0)


def point_fields(values: tuple) -> dict:
    return {name + "_pp": number(value) for name, value in zip(FIELDS, values, strict=True)}


def aggregate(days: list[Day]) -> dict[str, Flow]:
    sums = {s: sum((day.funds[s] for day in days if s in day.funds), Flow()) for s in SYMBOLS}
    sums["total"] = sum(sums.values(), Flow())
    require(sums["total"].net == days[-1].ending - days[0].initial, "累计损益与期末、期初资产差不符")
    return sums


def summarize(key: list, year: str, books: dict, runs: dict, tables: dict) -> dict:
    """Normalize each funded account before subtracting. Annual opening balances differ."""
    first, last = books["base"][0], books["base"][-1]
    block = {"start_close": first.previous, "start": first.day, "end": last.day, "sessions": len(books["base"]),
             "complete": first.day[5:7] == "01" and last.day[5:7] == "12" and last.day != CUT}
    prefix = [*key, "整段" if year == "total" else year, first.previous, first.day, last.day]
    raw, pp = {}, {}
    for side, days in books.items():
        initial, ending = days[0].initial, days[-1].ending
        raw[side] = aggregate(days)
        pp[side] = {s: v.points(initial) for s, v in raw[side].items()}
        rate = pp[side]["total"][-1]
        expected = runs[side]["return_pct"] if year == "total" else runs[side]["yearly"][year]
        require(abs(rate - dec(expected)) < D("0.000051"), f"{year} {side} 收益不符")
        block[side] = {"initial": number(initial, 2), "ending": number(ending, 2),
                       "annual_pct": runs[side]["annual_pct"] if year == "total" else None,
                       "return_pct": number(rate), "net_yuan": number(ending - initial, 2)}
    pp["diff"] = {s: subtract(pp["cross"][s], pp["base"][s]) for s in pp["base"]}
    block["diff"] = {"annual_pp": number(dec(block["cross"]["annual_pct"]) - dec(block["base"]["annual_pct"]), 4)
                     if year == "total" else None}
    for side, points in pp.items():
        record, total = block[side], points["total"]
        gross = [points[s][5] for s in SYMBOLS]
        require(abs(sum(gross) + total[6] - total[7]) < D("1e-20")
                and abs(sum(points[s][7] for s in SYMBOLS) - total[7]) < D("1e-20"), "产品与费用分解不符")
        record.update(point_fields(total), funds={})
        tables["comparison"].append([*prefix, NAMES[side], record.get("initial"), record.get("ending"),
                                     record.get("net_yuan"), *(number(n) for n in gross), *(number(n) for n in total),
                                     record.get("annual_pct", record.get("annual_pp"))])
        for s in SYMBOLS:
            entry = record["funds"][s] = point_fields(points[s])
            amounts = [None] * len(FIELDS)
            if side in raw:
                entry["net_yuan"] = number(raw[side][s].net, 2)
                amounts = [number(n, 6) for n in raw[side][s].amounts()]
            tables["funds"].append([*prefix, NAMES[side], s, *amounts, *(number(v) for v in points[s])])
    return block


def compare(key: list, books: dict, runs: dict, tables: dict, daily, checks: dict) -> dict:
    pairs = list(zip(books["base"], books["cross"], strict=True))
    for a, b in pairs:
        require((a.previous, a.day) == (b.previous, b.day), "组合日期不一致")
        fields, points = [], []
        for d in (a, b):
            flow = sum(d.funds.values(), Flow())
            points.append(flow.points(d.initial))
            fields.extend([d.initial, d.ending, d.cash, d.receivable, flow.net, round(points[-1][-1], 10)])
        diff = subtract(points[1], points[0])
        sources = [100 * (b.funds[s].gross / b.initial - a.funds.get(s, Flow()).gross / a.initial) for s in SYMBOLS]
        require(abs(sum(sources) + diff[6] - diff[7]) < D("1e-20"), "单日的四项来源与费用不符")
        daily.writerow(readable([*key, a.previous, a.day, *fields, *(round(x, 10) for x in (*sources, *diff))]))
    result = {"total": summarize(key, "total", books, runs, tables), "years": {}}
    for year, group in groupby(pairs, key=lambda pair: pair[0].day[:4]):
        left, right = zip(*group, strict=True)
        result["years"][year] = summarize(key, year, {"base": left, "cross": right}, runs, tables)
    for side, run in runs.items():
        # Re-link annual contributions to the original account using each year's actual initial assets.
        require(set(result["years"]) == set(run["yearly"]), "漏计年度")
        for s in SYMBOLS:
            linked = sum(v[side]["funds"][s]["net_pp"] * v[side]["initial"] / CAPITAL for v in result["years"].values())
            require(abs(linked - result["total"][side]["funds"][s]["net_pp"]) < 0.00001, "年度产品贡献未衔接到整段")
    checks["paired_years"] += len(result["years"])
    return result


PAIR = ["区间", "费用口径"]
BOOK = [*PAIR, "组合"]
PERIOD = [*PAIR, "归属", "期初收盘日", "开始日", "截止日", "组合"]
GROSS = [s + "扣费前(百分点)" for s in SYMBOLS]
POINTS = [name + "(百分点)" for name in LABELS]
MONEY = [name + "(元)" for name in LABELS]
BALANCE = ["期初资产(元)", "收盘资产(元)", "现金(元)", "应收(元)", "净损益(元)", "当日收益(%)"]


@contextmanager
def compressed(buffer: BytesIO, columns: list):
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0, compresslevel=6) as archive, \
            TextIOWrapper(archive, encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        yield writer


def collect(args: argparse.Namespace) -> dict:
    panel, prior, assets, curves, trades = inputs(args)
    tables = {
        "comparison": [[*PERIOD, "期初(元)", "期末(元)", "净损益(元)", *GROSS, *POINTS, "整段年化(%)或年化差(百分点)"]],
        "funds": [[*PERIOD, "基金", *MONEY, *POINTS]],
        "trades": [[*BOOK, "前收日", "成交日", "基金", "期初份额", "可比前收", "开盘价", "收盘价", "目标增减份额",
                    "实际模拟增减份额", "含滑点价", "佣金(元)", "滑点(元)", "逐笔后现金(元)", "成交后份额"]],
        "events": [[*BOOK, "日期", "基金", "事件", "当日调仓前份额", "金额(元)", "说明"]],
    }
    ledger_header = [*BOOK, "前收日", "收盘日", "基金", "前收份额", "原始前收", "调仓前份额", "可比前收", "开盘价",
                     "收盘价", "成交份额变化", "收盘份额", "收盘估值单价", *MONEY, *POINTS]
    daily_header = [*PAIR, "前收日", "当日", *(NAMES[s] + name for s in MIXES for name in BALANCE),
                    *("相对" + name for name in (*GROSS, *POINTS))]
    checks = dict.fromkeys(("books", "days", "trades", "navs", "fund_days", "paired_years", "max_rounding_yuan",
                           "entitlements", "split_days", "halt_days"), 0)
    report = {"through": CUT, "base_hash": prior["base_hash"], "protocol": PROTOCOL, "archives": PINS,
              "symbols": SYMBOLS, "capital": int(CAPITAL), "checks": checks, "periods": {}}
    ledgers, balances = BytesIO(), BytesIO()
    with compressed(ledgers, ledger_header) as ledger, compressed(balances, daily_header) as daily:
        for period, (start, stop) in PERIODS.items():
            begin = bisect_left(panel.days, start)
            end = bisect_left(panel.days, stop) if stop else len(panel.days)
            days = panel.days[begin - 1:end]
            block = report["periods"][period] = {}
            for fee, costs in CHARGES.items():
                key, books, runs = [PERIOD_LABELS[period], COST_LABELS[fee]], {}, {}
                for side, weights in MIXES.items():
                    index = period, fee, side
                    data = {s: assets[s] for s in weights}
                    run = runs[side] = simulate(panel.days, data, period, costs, weights)
                    match_exports(run, curves[index], trades[index], prior["periods"][period][fee][side])
                    books[side] = account([*key, NAMES[side]], days, run, curves[index], data, weights, costs,
                                          tables, ledger, checks)
                block[fee] = compare(key, books, runs, tables, daily, checks)
    require(checks["trades"] == len(tables["trades"]) - 1 == sum(map(len, trades.values())), "成交行数不一致")
    require(checks["navs"] == sum(map(len, curves.values())), "净值行数不一致")
    payload = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    args.output.mkdir(parents=True, exist_ok=False)
    for name, rows in tables.items():
        write_csv(args.output / f"{name}.csv", rows)
    write_exclusive(args.output / "ledger.csv.gz", ledgers.getvalue())
    write_exclusive(args.output / "daily.csv.gz", balances.getvalue())
    write_exclusive(args.output / "contributions.json", payload.encode())
    return {"checks": checks, "sha256": sha256(payload.encode()).hexdigest()}


def main() -> None:
    parser = argparse.ArgumentParser(description="用冻结归档独立核算跨市场组合的隔夜、日内、分红与费用贡献")
    for name in (*PINS, "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--protocol", type=Path, default=Path(__file__).resolve().parents[2] / "docs/contributions.md")
    args = parser.parse_args()
    require(not args.output.exists(), "请指定尚未存在的输出目录")
    require(sha256(args.protocol.read_bytes()).hexdigest() == PROTOCOL, "归因口径摘要不符")
    print(json.dumps(collect(args), ensure_ascii=False))


if __name__ == "__main__":
    main()
