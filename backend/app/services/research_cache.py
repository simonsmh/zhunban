"""A disposable cache of the historical ETF projection. Never cache a registration or live quote."""
from __future__ import annotations

import asyncio
from functools import lru_cache
from hashlib import sha256
import json
import logging
from pathlib import Path
import sys

from app.config import get_settings
from app.db.datasets import read_dataset, save_dataset
from app.engine.annual import BENCHMARK, research_report
from app.services.data_products import Product, matched_raw_edition
from app.services.research_data import data_digest

logger = logging.getLogger(__name__)
KEY = "cache.annual.v1"
FIELDS = frozenset(("hash", "checked", "checked_open", "as_of", "fetched_at", "capital", "universe", "periods",
                    "missing", "entries", "allocation", "diversification", "actions", "dividend_count", "split_count"))


@lru_cache(maxsize=1)
def _source_version() -> str:
    root = Path(__file__).resolve().parents[1]
    version = sha256(sys.implementation.cache_tag.encode())
    # Cover the full dependency closure of annual.research_report, including dated supplement files.
    for name in ("engine/annual.py", "engine/allocation.py", "engine/entries.py", "engine/attribution.py",
                 "services/fund_events.py", "services/research_data.py", "data/etf_events.json",
                 "data/diversification.json", "data/replication.json", "data/execution.json", "data/capital.json"):
        source = root / name
        version.update(name.encode())
        version.update(sha256(source.read_bytes()).digest() if source.is_file() else b"missing")
    return version.hexdigest()


@lru_cache(maxsize=1)
def _version() -> str:
    return sha256((sys.version + _source_version()).encode()).hexdigest()


def _digest(obj: dict) -> str:
    # Preserve the public ordering of strategies, trades and dates across a container switch.
    return sha256(json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _identity(raw: dict) -> str:
    if data_digest(raw["assets"]) != raw["hash"]:
        raise ValueError("基础行情摘要不匹配")
    return _version() + "." + _digest(raw)


def _read(cache: dict, identity: str, raw: dict) -> dict | None:
    report = cache["report"]
    if (cache["identity"] == identity and set(report) == FIELDS
            and matched_raw_edition(Product.ANNUAL, raw["end"], raw["hash"],
                                    through=report["as_of"], data_hash=report["hash"])
            and report["fetched_at"] == raw["fetched_at"]
            and _digest(report) == cache["digest"]):
        return report
    return None


def _prefix(report: dict, raw: dict) -> bool:
    # Recheck every input through the old cutoff. Includes splits, ex-dates and actual payment dates.
    through = report["as_of"]
    return (through <= raw["end"] and through in raw["assets"][BENCHMARK]["bars"]
            and report["hash"] == data_digest(raw["assets"], through))


def _previous(cache: dict, raw: dict) -> dict | None:
    report = cache["report"]
    if (cache["identity"].startswith(_version() + ".") and set(report) == FIELDS
            and report["as_of"] < raw["end"] and _digest(report) == cache["digest"] and _prefix(report, raw)):
        return report
    return None


def _packaged_prefix(raw: dict) -> dict | None:
    # Only closed entry windows and training results are shipped. The aggregate
    # is optional, and cannot override an upstream correction or engine change.
    path = Path(__file__).resolve().parents[1] / "data" / "annual_prefix.json"
    try:
        payload = path.read_bytes()
        if sha256(payload).hexdigest() != "0fbe75c7306a762e4b6c514b3355eb7df4c056e22cb2ba55d37a018022782e0d":
            return None
        fragment = json.loads(payload)
        if fragment["source"] == _source_version() and _prefix(fragment, raw):
            return fragment
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("Historical summary unavailable, recalculating")
    return None


def _project(raw: dict, previous: dict | None) -> tuple[dict, str]:
    source = "extended" if previous else "packaged"
    completed = previous or _packaged_prefix(raw)
    if completed:
        try:
            return research_report(raw, completed=completed), source
        except (KeyError, TypeError, IndexError, ValueError):
            logger.warning("Incomplete historical summary, recalculating")
    return research_report(raw), "replayed"


async def historical_report(raw: dict) -> tuple[dict, str]:
    """Only completed windows and years can survive a changed reporting date."""
    identity = await asyncio.to_thread(_identity, raw)
    previous = None
    try:
        cache = await read_dataset(KEY)
        if cache:
            report = await asyncio.to_thread(_read, cache, identity, raw)
            if report:
                return report, "restored"
            previous = await asyncio.to_thread(_previous, cache, raw)
    except Exception as exc:
        logger.warning("Historical projection cache unavailable: %s", type(exc).__name__)
    report, source = await asyncio.to_thread(_project, raw, previous)
    if get_settings().enable_live_upstream and set(report) == FIELDS:
        try:
            digest = await asyncio.to_thread(_digest, report)
            await save_dataset(KEY, {"identity": identity, "digest": digest, "report": report})
        except Exception as exc:
            logger.warning("Historical projection cache not saved: %s", type(exc).__name__)
    return report, source
