from __future__ import annotations

import json
import logging
from time import monotonic
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


class SharedChartCache:
    def __init__(self, url: str) -> None:
        self._client = Redis.from_url(
            url, socket_connect_timeout=0.15, socket_timeout=0.15, retry=Retry(NoBackoff(), 0)
        )
        self._retry_after = 0.0

    def _defer_retry(self, error: RedisError) -> None:
        if monotonic() >= self._retry_after:
            logger.warning("Chart cache unavailable (%s); using upstream data", type(error).__name__)
        self._retry_after = monotonic() + 5

    async def get(self, key: str) -> dict[str, Any] | None:
        if monotonic() < self._retry_after:
            return None
        try:
            raw = await self._client.get(key)
        except RedisError as error:
            self._defer_retry(error)
            return None
        if raw is None:
            return None
        try:
            payload = json.loads(raw)
        except ValueError:
            return None
        return payload if isinstance(payload, dict) and payload.get("status") == "OK" else None

    async def get_json(self, key: str) -> dict[str, Any] | None:
        """Raw JSON cache read without the chart payload status check.

        Used for shared upstream payloads (indices / pools bundle) so several
        backend instances reuse one source fetch.
        """
        if monotonic() < self._retry_after:
            return None
        try:
            raw = await self._client.get(key)
        except RedisError as error:
            self._defer_retry(error)
            return None
        if raw is None:
            return None
        try:
            payload = json.loads(raw)
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def set_json(self, key: str, payload: dict[str, Any], ttl: int) -> None:
        """Raw JSON cache write (see get_json)."""
        if monotonic() < self._retry_after:
            return
        try:
            await self._client.set(key, json.dumps(payload, ensure_ascii=False), ex=ttl)
        except RedisError as error:
            self._defer_retry(error)

    async def set(self, key: str, payload: dict[str, Any], ttl: int) -> None:
        if monotonic() < self._retry_after:
            return
        try:
            await self._client.set(key, json.dumps(payload, ensure_ascii=False), ex=ttl)
        except RedisError as error:
            self._defer_retry(error)

    async def close(self) -> None:
        await self._client.aclose()
