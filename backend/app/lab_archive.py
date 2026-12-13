"""Seed the four verified market histories when an upstream history download is unavailable."""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from app.archive_io import load_archive
from app.db.datasets import read_dataset, save_datasets
from app.db.session import engine, init_db
from app.engine.lab import BAR_HASH, validate_prices
from app.engine.risk_model import PRICE_HASH
from app.services.lab import KEY


async def seed(path: Path) -> None:
    _, data = load_archive(path, PRICE_HASH, require_pin=True, limit=4 * 1024 * 1024)
    bars = {sym: row["east"] for sym, row in data["symbols"].items()}
    validate_prices(bars)
    try:
        await init_db()
        old = await read_dataset(KEY)
        if old is not None:
            validate_prices(old)
        else:
            await save_datasets({KEY: bars}, insert_only=True)
        validate_prices(await read_dataset(KEY))
        print(f"{len(bars)} ETFs · {sum(map(len, bars.values()))} daily prices · {BAR_HASH}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    asyncio.run(seed(parser.parse_args().file))
