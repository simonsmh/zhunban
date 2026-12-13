"""Opt in to an initial 60-session THS study. Run with the scheduler stopped."""
from __future__ import annotations

import asyncio
import json

from app.db.session import engine, init_db
from app.services.overnight import overnight


async def main() -> None:
    try:
        await init_db()
        await overnight.restore()
        if overnight.error:
            raise ValueError(overnight.error)
        await overnight.refresh(None, backfill=True)
        report = overnight.report
        if not report:
            raise ValueError("没有可用归档")
        print(json.dumps({"through": report["through"], "hash": report["hash"],
                          "samples": {k: w["metrics"]["gap"]["n"] for k, w in report["windows"].items()}},
                         ensure_ascii=False))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
