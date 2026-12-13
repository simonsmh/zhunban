"""Small public data archives shared by HTTP, the scheduler and the research CLI."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from typing import Any
import zlib

from sqlalchemy import delete, select

from app.db.models import MarketDataset
from app.db.session import AsyncSessionLocal


async def read_dataset(key: str) -> dict[str, Any] | None:
    async with AsyncSessionLocal() as db:
        saved = await db.get(MarketDataset, key)
    if saved is None:
        return None
    return await asyncio.to_thread(lambda: json.loads(zlib.decompress(saved.payload)))


def _compress(data: dict[str, Any]) -> bytes:
    return zlib.compress(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(), 3)


async def read_datasets(keys: tuple[str, ...]) -> dict[str, dict]:
    # Read related snapshots with a single statement, even under READ COMMITTED.
    async with AsyncSessionLocal() as db:
        rows = (await db.scalars(select(MarketDataset).where(MarketDataset.key.in_(keys)))).all()
    return await asyncio.to_thread(lambda: {r.key: json.loads(zlib.decompress(r.payload)) for r in rows})


async def save_datasets(data: dict[str, dict], *, insert_only: bool = False) -> None:
    payloads = await asyncio.to_thread(lambda: {k: _compress(v) for k, v in data.items()})
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with AsyncSessionLocal.begin() as db:
        for key, payload in payloads.items():
            row = MarketDataset(key=key, payload=payload, updated_at=now)
            if insert_only:
                db.add(row)
            else:
                await db.merge(row)


async def save_dataset(key: str, data: dict[str, Any]) -> None:
    await save_datasets({key: data})


async def prune_datasets(prefix: str, keep_from: str) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(delete(MarketDataset).where(
            MarketDataset.key.startswith(prefix), MarketDataset.key < prefix + keep_from,
        ))
        await db.commit()
