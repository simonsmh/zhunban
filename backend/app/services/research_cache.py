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
from app.engine.annual import research_report
from app.services.research_data import data_digest

logger = logging.getLogger(__name__)
KEY = "cache.annual.v1"
FIELDS = frozenset(("hash", "checked", "checked_open", "as_of", "fetched_at", "capital", "universe", "periods",
                    "missing", "entries", "allocation", "diversification", "actions", "dividend_count", "split_count"))


@lru_cache(maxsize=1)
def _version() -> str:
    root = Path(__file__).resolve().parents[1]
    version = sha256(sys.version.encode())
    # Cover the full dependency closure of annual.research_report, including dated supplement files.
    for name in ("engine/annual.py", "engine/allocation.py", "engine/entries.py", "engine/attribution.py",
                 "services/fund_events.py", "services/research_data.py", "data/etf_events.json",
                 "data/diversification.json", "data/replication.json", "data/execution.json", "data/capital.json"):
        source = root / name
        version.update(name.encode())
        version.update(sha256(source.read_bytes()).digest() if source.is_file() else b"missing")
    return version.hexdigest()


def _digest(obj: dict) -> str:
    # Preserve the public ordering of strategies, trades and dates across a container switch.
    return sha256(json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _identity(raw: dict) -> str:
    if data_digest(raw["assets"]) != raw["hash"]:
        raise ValueError("基础行情摘要不匹配")
    return _version() + "." + _digest(raw)


def _read(cache: dict, identity: str, raw: dict) -> dict | None:
    report = cache["report"]
    if (cache["identity"] == identity and set(report) == FIELDS and report["hash"] == raw["hash"]
            and report["as_of"] == raw["end"] and report["fetched_at"] == raw["fetched_at"]
            and _digest(report) == cache["digest"]):
        return report
    return None


async def historical_report(raw: dict) -> tuple[dict, str]:
    """Trust only exact inputs and matching calculation code. A miss falls back to full replay."""
    identity = await asyncio.to_thread(_identity, raw)
    try:
        cache = await read_dataset(KEY)
        if cache:
            report = await asyncio.to_thread(_read, cache, identity, raw)
            if report:
                return report, "restored"
    except Exception as exc:
        logger.warning("Historical projection cache unavailable: %s", type(exc).__name__)
    report = await asyncio.to_thread(research_report, raw)
    if get_settings().enable_live_upstream and set(report) == FIELDS:
        try:
            digest = await asyncio.to_thread(_digest, report)
            await save_dataset(KEY, {"identity": identity, "digest": digest, "report": report})
        except Exception as exc:
            logger.warning("Historical projection cache not saved: %s", type(exc).__name__)
    return report, "replayed"
