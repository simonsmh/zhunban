"""Check the configured backend Redis connection without printing its URL or key names."""
from __future__ import annotations

import asyncio
import json
from secrets import token_bytes, token_hex
from time import monotonic, time_ns

from app.config import get_settings
from app.services.chart_cache import open_client


async def check() -> dict:
    url = get_settings().redis_url
    if not url:
        return {"market_cache": "local"}
    client = open_client(url)
    key, value = "zhunban:probe:" + token_hex(16), token_bytes(32)
    try:
        started = monotonic()
        if not await client.ping():
            raise ValueError("PING")
        auth_ms = round((monotonic() - started) * 1000)
        started = monotonic()
        if not await client.set(key, value, nx=True, pxat=time_ns() // 1_000_000 + 30_000):
            raise ValueError("SET")
        try:
            if await client.get(key) != value or not 0 < await client.pttl(key) <= 30_000:
                raise ValueError("GET or expiry")
        finally:
            await client.delete(key)
        return {"market_cache": "ready", "tls": url.lower().startswith("rediss://"),
                "connect_ping_ms": auth_ms, "mean_command_ms": round((monotonic() - started) * 250, 1)}
    finally:
        await client.aclose()


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(check())))
    except Exception as exc:
        print(json.dumps({"market_cache": "fallback", "error": type(exc).__name__}))
        raise SystemExit(1) from None
