"""One-shot public lunch comparison; never runs in the deployed service."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")
HOST = "https://zhunban.simonsmh.cc"
PUBLIC = {
    "health": "/api/health",
    "market": "/api/market/overview",
    "etf": "/api/etfs",
    "annual": "/api/research?view=screen",
    "lab": "/api/research/lab",
}
MAX_BYTES = 12 * 1024 * 1024
SCOPE = "anonymous published lunch snapshots and frozen identities; not full-session supplier reliability"


class RedirectDenied(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never follow even a same-host redirect to another route.


def read_public(path: str) -> dict:
    if path not in PUBLIC.values():
        raise ValueError("not an approved public route")
    request = Request(HOST + path, headers={"Accept": "application/json", "Cache-Control": "no-cache"},
                      method="GET")
    with build_opener(RedirectDenied()).open(request, timeout=12) as response:
        if response.status != 200 or response.headers.get("Set-Cookie"):
            raise ValueError("not an anonymous 200")
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("public snapshot too large")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("not a public snapshot object")
    if path == PUBLIC["market"] and not anonymous_market(result):
        raise ValueError("not the public market snapshot")
    return result


def lunch(at: datetime) -> bool:
    if at.utcoffset() is None:
        return False
    local = at.astimezone(SH)
    return local.weekday() < 5 and time(11, 45) <= local.time() < time(12, 45)


def is_hash(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def entity(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def valid_day(value: object) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def anonymous_market(snapshot: dict) -> bool:
    return snapshot.get("private_account") is False and not (
        {"account", "workspace", "positions", "watchlist", "trade_summary", "auction_valid_count"} & snapshot.keys()
    )


def aware(value: object) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        return stamp.astimezone(SH) if isinstance(stamp, datetime) and stamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def at_last_morning_slot(slot: object) -> bool:
    return isinstance(slot, str) and slot in ("11:29", "11:30")


def grade(now: datetime, payloads: dict[str, dict], failures: dict, baseline: dict | None = None, *,
          finished: datetime | None = None) -> dict:
    started = now.astimezone(SH)
    finished = (finished or started).astimezone(SH)
    day = started.date().isoformat()
    health, market, etf = (entity(payloads.get(name)) for name in ("health", "market", "etf"))
    annual, lab = (entity(payloads.get(name)) for name in ("annual", "lab"))
    report, study = entity(annual.get("report")), entity(lab.get("study"))
    risk, breadth = entity(market.get("risk")), entity(market.get("breadth_summary"))
    items = etf["items"] if isinstance(etf.get("items"), list) else []
    caps = [risk.get("total_pos_cap"), risk.get("single_pos_cap")]
    pinned = {"annual_day": report.get("as_of"), "annual_hash": report.get("hash"),
              "lab_day": study.get("through"), "lab_hash": study.get("data_hash"),
              "lab_price_archive_hash": study.get("prices_hash")}
    server_stamp = aware(health.get("timestamp"))
    raw_breadth_status = breadth.get("status")
    breadth_status = raw_breadth_status if isinstance(raw_breadth_status, str) else None
    known_not_live = ("closed", "stale", "missing", "unverified", "wrong_session", "outside_window", "display_only")
    covered = etf.get("covered")
    prior_session = etf.get("previous_date")
    checks = {
        "five_public_reads": set(payloads) == set(PUBLIC),
        "observed_lunch_window": lunch(started) and lunch(finished)
            and timedelta() <= finished - started <= timedelta(seconds=55),
        "same_market_session": market.get("trade_date") == day,
        "health_current_for_this_sample": health.get("status") == "ok" and server_stamp is not None
            and started - timedelta(seconds=5) <= server_stamp <= finished,
        "no_account_fields": anonymous_market(market),
        "lunch_entries_closed": market.get("entry_status") == "closed"
            and all(type(value) in (int, float) and value == 0 for value in caps),
        "breadth_not_live_at_lunch": (
            True if breadth_status in known_not_live else False if breadth_status in ("fresh", "live") else None),
        "etf_catalog_available": bool(items),
        "etf_last_morning_snapshot": etf.get("date") == day and at_last_morning_slot(etf.get("slot"))
            and etf.get("stale") is False and type(covered) is int and 0 < covered <= len(items),
        "annual_matches_its_archive": annual.get("error") is None and valid_day(pinned["annual_day"])
            and pinned["annual_day"] < day and annual.get("expected_date") == pinned["annual_day"],
        "pinned_identities_present": valid_day(pinned["annual_day"]) and valid_day(pinned["lab_day"])
            and pinned["annual_day"] < day and pinned["lab_day"] < day and all(
            is_hash(pinned[name]) for name in ("annual_hash", "lab_hash", "lab_price_archive_hash")),
    }
    credible_last_close = (checks["etf_last_morning_snapshot"] and valid_day(prior_session) and prior_session < day)
    checks["annual_matches_last_closed_session"] = (
        pinned["annual_day"] == prior_session and checks["annual_matches_its_archive"] if credible_last_close else None
    )
    if checks["pinned_identities_present"]:
        if pinned["lab_day"] == pinned["annual_day"]:
            checks["same_cutoff_same_data_hash"] = pinned["annual_hash"] == pinned["lab_hash"]
            pairing = "same_cutoff"
            checks["lab_ready"] = lab.get("error") is None
        elif pinned["lab_day"] < pinned["annual_day"]:
            # A shorter paired result is an intentional publication; the joint
            # raw prefix isn't public and cannot be validated by this smoke test.
            pairing = "older_pair_prefix_not_public"
            checks["lab_ready"] = lab.get("error") in (None, "新收盘尚未完成跨市场核验，暂用上次结果")
        else:
            pairing = "pair_ahead_unexpected"
            checks["pair_not_ahead"] = False
    else:
        pairing = "unknown"
    if baseline is not None:
        previous = baseline.get("pinned")
        previous_at = aware(baseline.get("checked_at"))
        comparable = (isinstance(previous, dict) and baseline.get("scope") == SCOPE
                      and previous_at is not None and previous_at.date() == started.date()
                      and lunch(previous_at) and previous_at < started
                      and entity(baseline.get("checks")).get("pinned_identities_present") is True
                      and checks["pinned_identities_present"]
                      and previous.get("annual_day") == pinned["annual_day"]
                      and previous.get("lab_day") == pinned["lab_day"])
        checks["same_pin_as_pre_release"] = previous == pinned if comparable else None
    data_feeds = entity(health.get("data_feeds"))
    attempts = entity(data_feeds.get("market_breadth"))
    return {
        "started_at": started.isoformat(),
        "checked_at": finished.isoformat(),
        "server_health_at": server_stamp.isoformat() if server_stamp else None,
        "scope": SCOPE,
        "failures": failures,
        "checks": checks,
        "result": "noon_checks_passed" if all(value is True for value in checks.values()) else "noon_checks_incomplete",
        "market": {"trade_date": market.get("trade_date"), "entry_status": market.get("entry_status"),
                   "caps": caps, "breadth_status": breadth_status or "unknown", "breadth_quote_at": breadth.get("observed_at"),
                   "breadth_last_received_at": breadth.get("received_at"),
                   "attempts": {k: {"status": entity(attempts[k]).get("status"),
                                    "checked_at": entity(attempts[k]).get("checked_at")}
                                for k in ("eastmoney", "xuangubao") if k in attempts}},
        "etf": {"date": etf.get("date"), "previous_date": prior_session, "slot": etf.get("slot"), "count": len(items),
                "covered": etf.get("covered"), "stale": etf.get("stale")},
        "pinned": pinned,
        "pairing": pairing,
        "archive_expected_as_of": annual.get("expected_date"),
        "archive_flags": {"annual_error": bool(annual.get("error")), "lab_error": bool(lab.get("error"))},
        "market_cache": health.get("market_cache"),
    }


def once(now: datetime, read=read_public, baseline: dict | None = None, *, end_clock=None) -> dict:
    if not lunch(now):
        raise ValueError("outside the 11:45–12:45 Shanghai weekday lunch audit window")
    payloads, failures = {}, {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        inputs = {name: pool.submit(read, path) for name, path in PUBLIC.items()}
        for name, future in inputs.items():
            try:
                payloads[name] = future.result()
            except HTTPError as exc:
                failures[name] = f"HTTP {exc.code}"
            except Exception as exc:
                failures[name] = type(exc).__name__
    return grade(now, payloads, failures, baseline, finished=end_clock() if end_clock else now)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", type=Path, help="a previous local JSON summary from this tool")
    args = parser.parse_args()
    now = datetime.now(SH)
    if not lunch(now):
        parser.exit(2, "Use once during the 11:45–12:45 Shanghai weekday lunch window.\n")
    baseline = None
    if args.compare:
        try:
            baseline = entity(json.loads(args.compare.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            baseline = {}  # Still take the one observation; do not claim comparison.
    summary = once(now, baseline=baseline, end_clock=lambda: datetime.now(SH))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["result"] == "noon_checks_passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
