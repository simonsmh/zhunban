"""Reuse the compressed bytes of a versioned public market response."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import gzip

from fastapi import Request, Response
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import Receive, Scope, Send


def _gzip_allowed(headers: Headers) -> bool:
    # The framework's substring match alone treats gzip;q=0 as an opt-in.
    for value in headers.getlist("accept-encoding"):
        for token in value.lower().split(","):
            name, _, params = token.partition(";")
            if name.strip() != "gzip":
                continue
            for part in params.split(";"):
                key, _, weight = part.partition("=")
                if key.strip() == "q":
                    try:
                        return 0 < float(weight) <= 1
                    except ValueError:
                        return False
            return True
    return False


class NegotiatedGZip(GZipMiddleware):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not _gzip_allowed(Headers(scope=scope)):
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


class Publication:
    """One fixed route and projection per instance. No user-specific responses or headers."""

    def __init__(self) -> None:
        self._cache: tuple[str, bytes] | None = None
        self._lock = asyncio.Lock()

    async def response(self, request: Request, tag: str, body: Callable[[], bytes]) -> Response:
        headers = {"ETag": tag, "Vary": "Accept-Encoding"}
        if tag in {v.strip() for v in request.headers.get("if-none-match", "").split(",")}:
            return Response(status_code=304, headers=headers)
        if not _gzip_allowed(request.headers):
            return Response(body(), media_type="application/json", headers=headers)

        hit = self._cache
        if not hit or hit[0] != tag:
            # Snapshot before yielding. A new daily report may replace the source while we wait.
            data = body()
            if len(data) < 1000:
                return Response(data, media_type="application/json", headers=headers)
            async with self._lock:
                hit = self._cache
                if not hit or hit[0] != tag:
                    compressed = await asyncio.to_thread(gzip.compress, data, compresslevel=3, mtime=0)
                    hit = self._cache = tag, compressed
        headers["Content-Encoding"] = "gzip"
        return Response(hit[1], media_type="application/json", headers=headers)
