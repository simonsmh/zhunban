"""Optional shared cache for public quotes. Never wait for a TLS handshake on a page request."""
from __future__ import annotations

import asyncio
import json
import logging
from time import monotonic, time_ns
from typing import Any
from urllib.parse import urlsplit

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)
NETWORK_ERRORS = (RedisError, OSError, asyncio.TimeoutError, ValueError)
READ_BUDGET = 0.35
MAX_READS = 4
MAX_WRITES = 64


def open_client(url: str) -> Redis:
    address = urlsplit(url)
    tls = address.scheme == "rediss"
    if (address.hostname or "").lower().endswith(".upstash.io") and not tls:
        raise ValueError("Upstash requires rediss://")
    return Redis.from_url(
        url, socket_connect_timeout=3 if tls else 0.3, socket_timeout=3 if tls else 0.2,
        retry=Retry(NoBackoff(), 0), max_connections=MAX_READS + 2,
    )


class SharedChartCache:
    def __init__(self, url: str) -> None:
        self._client = open_client(url)
        self.status = "connecting"
        self._retry_after = 0.0
        self._warmup: asyncio.Task | None = None
        self._writes: dict[str, tuple[str, int]] = {}
        self._writer: asyncio.Task | None = None
        self._reads: set[asyncio.Task] = set()

    def start(self) -> None:
        if self.status in ("ready", "closed") or self._warmup or monotonic() < self._retry_after:
            return
        self.status = "connecting"
        self._warmup = asyncio.create_task(self._warm(), name="connect-market-cache")

    def _defer_retry(self, error: Exception) -> None:
        if self.status == "closed":
            return
        if self.status != "fallback":
            logger.warning("Chart cache unavailable (%s); using upstream data", type(error).__name__)
        self.status = "fallback"
        self._retry_after = monotonic() + 15
        self._writes.clear()

    async def _warm(self) -> None:
        try:
            if not await self._client.ping():
                raise RedisError("PING")
            if self.status != "closed":
                self.status = "ready"
                self._schedule_flush()
        except NETWORK_ERRORS as error:
            self._defer_retry(error)
        finally:
            self._warmup = None

    async def get(self, key: str) -> dict[str, Any] | None:
        payload = await self.get_json(key)
        return payload if payload and payload.get("status") == "OK" else None

    async def _read(self, key: str) -> dict[str, Any] | None:
        try:
            raw = await self._client.get(key)
        except NETWORK_ERRORS as error:
            self._defer_retry(error)
            return None
        return self._decode(raw)

    @staticmethod
    def _decode(raw: bytes | str | None) -> dict[str, Any] | None:
        if not isinstance(raw, (bytes, str)):
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    async def startup_charts(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        """Read the small set of closed index charts over a single warm TLS connection.

        Only the startup task awaits this. Normal requests retain their own read budget.
        Pipelines keep the original keys and expirations intact.
        """
        if not keys or len(keys) > MAX_READS:
            return {}
        # During a rolling deploy the Redis TLS handshake can finish after the server
        # starts accepting requests. Retry a transport failure once in the startup
        # task, respecting the normal connection cooldown. Empty keys are final.
        values = await self._read_startup(keys)
        if values is None and self.status == "fallback":
            await asyncio.sleep(max(0.0, self._retry_after - monotonic()))
            values = await self._read_startup(keys)
        return values or {}

    async def _read_startup(self, keys: list[str]) -> dict[str, dict[str, Any]] | None:
        self.start()
        if self._warmup:
            await asyncio.shield(self._warmup)
        if self.status != "ready":
            return None
        try:
            async with self._client.pipeline(transaction=False) as pipe:
                for key in keys:
                    pipe.get(key)
                values = await pipe.execute(raise_on_error=False)
        except NETWORK_ERRORS as error:
            self._defer_retry(error)
            return None
        return {key: value for key, raw in zip(keys, values) if (value := self._decode(raw)) is not None}

    async def get_json(self, key: str) -> dict[str, Any] | None:
        if self.status != "ready":
            self.start()
            return None
        if len(self._reads) >= MAX_READS:
            return None
        # A new pooled connection may take several round trips. Let a slow read finish in
        # the background so later requests can reuse its TLS session, but ignore its result.
        task = asyncio.create_task(self._read(key), name="read-market-cache")
        self._reads.add(task)
        task.add_done_callback(self._reads.discard)
        done, _ = await asyncio.wait([task], timeout=READ_BUDGET)
        return task.result() if done else None

    def _schedule_flush(self) -> None:
        if self.status == "ready" and self._writes and not self._writer:
            self._writer = asyncio.create_task(self._flush(), name="publish-market-cache")

    async def _flush(self) -> None:
        try:
            while self._writes and self.status == "ready":
                batch, self._writes = self._writes, {}
                async with self._client.pipeline(transaction=False) as pipe:
                    now = time_ns() // 1_000_000
                    for key, (body, deadline) in batch.items():
                        # No extension of a market quote's lifetime during a slow connection.
                        if deadline > now:
                            pipe.set(key, body, pxat=deadline)
                    await pipe.execute()
        except NETWORK_ERRORS as error:
            self._defer_retry(error)
        finally:
            self._writer = None
            self._schedule_flush()

    async def set_json(self, key: str, payload: dict[str, Any], ttl: int) -> None:
        self.start()
        if self.status not in ("ready", "connecting") or ttl <= 0:
            return
        if key not in self._writes and len(self._writes) >= MAX_WRITES:
            return
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self._writes[key] = body, time_ns() // 1_000_000 + ttl * 1000
        self._schedule_flush()

    async def set(self, key: str, payload: dict[str, Any], ttl: int) -> None:
        await self.set_json(key, payload, ttl)

    async def close(self) -> None:
        self.status = "closed"
        self._writes.clear()
        tasks = [task for task in (self._warmup, self._writer, *self._reads) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._client.aclose()
