from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket

from app.access import Access, current_access


class WebSocketManager:
    """Public market frames, isolated private alerts and immediate session revocation."""

    def __init__(self) -> None:
        self._connections: dict[WebSocket, Access] = {}
        self._market: dict | None = None
        self._market_lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept(subprotocol=getattr(websocket.state, "socket_protocol", None))
        self._connections[websocket] = current_access.get()

    async def disconnect(self, websocket: WebSocket) -> None:
        self._connections.pop(websocket, None)

    @property
    def active_count(self) -> int:
        return len(self._connections)

    async def revoke(self, session: str) -> None:
        for ws, access in list(self._connections.items()):
            if access.session == session:
                await self.disconnect(ws)
                try:
                    await ws.close(code=1008)
                except RuntimeError:
                    pass

    async def market_update(self, read) -> None:
        """One ordered public stream. Include only the changed suffix of the minute series."""
        async with self._market_lock:
            if not self.active_count:
                self._market = None
                return
            current = read()
            prior = self._market
            if prior and prior["version"] == current["version"]:
                return
            self._market = current
            if not prior or prior["trade_date"] != current["trade_date"]:
                await self.broadcast("market_overview", current)
                return
            changed = {k: v for k, v in current.items() if prior.get(k) != v}
            payload = {"base": prior["version"], "fields": changed}
            if "intraday_series" in changed:
                old, new = prior["intraday_series"], changed.pop("intraday_series")
                i = 0
                while i < min(len(old), len(new)) and old[i] == new[i]:
                    i += 1
                payload["series"] = {"keep": i, "append": new[i:]}
            await self.broadcast("market_patch", payload)

    async def account_changed(self, writer: Access, topic: str) -> int:
        """No private objects on the wire. Each permitted viewer refreshes via its own HTTP session."""
        strategy = {"funds": "long", "watchlist": "short", "portfolio": "short"}.get(topic)
        if not strategy or not writer.allows(strategy):
            return 0
        return await self.broadcast("account_changed", {"topic": topic}, recipient=writer, strategy=strategy)

    async def broadcast(self, event_type: str, payload: Any, *, recipient: Access | None = None,
                        strategy: str | None = None) -> int:
        public = event_type in {"market_overview", "market_patch", "news_changed", "news_sources",
                                "etf_changed", "research_changed", "lab_changed"}
        if not public and recipient is None:
            return 0
        message = json.dumps({"type": event_type, "data": payload}, ensure_ascii=False, default=str)

        async def send(ws: WebSocket, viewer: Access) -> int:
            try:
                if not viewer.active:
                    await self.disconnect(ws)
                    await ws.close(code=1008)
                    return 0
                if recipient and event_type == "account_changed":
                    if not strategy or viewer.account != recipient.account or not viewer.allows(strategy):
                        return 0
                elif recipient:
                    action = None if event_type == "news_changed" else "subscribe"
                    if viewer.grant != recipient.grant or not viewer.allows(strategy, action):
                        return 0
                await asyncio.wait_for(ws.send_text(message), timeout=2)
                return 1
            except Exception:
                await self.disconnect(ws)
                return 0

        return sum(await asyncio.gather(*(send(ws, viewer) for ws, viewer in list(self._connections.items()))))


ws_manager = WebSocketManager()
