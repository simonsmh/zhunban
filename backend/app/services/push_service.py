from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse
import unicodedata
from typing import Any, Optional

import httpx
from pywebpush import WebPushException, webpush
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.access import Access, grants, public_workspace
from app.config import get_settings
from app.db.models import AlertHistory, PushSubscription, PushDelivery, NewsEvent, EtfWatch
from app.db.scheduled import recipients
from app.db.session import scoped_session
from app.services import feed_health
from app.services.etf_board import etf_board
from app.services.news_service import watched_codes
from app.engine.rules import RuleSignal
from app.services.market_data import MARKET_TIMEZONE, poll_mode_for
from app.services.ws_manager import ws_manager

logger = logging.getLogger(__name__)


HOSTS = {
    "WEBPUSH": {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"},
    "WECOM": {"qyapi.weixin.qq.com"}, "DINGTALK": {"oapi.dingtalk.com"},
    "FEISHU": {"open.feishu.cn"}, "BARK": {"api.day.app"},
}


def allowed_endpoint(channel: str, endpoint: str) -> bool:
    try:
        url = urlparse(endpoint)
        if (url.scheme != "https" or not url.hostname or url.username or url.password or url.port not in (443, None)
                or url.fragment or not url.path or any(c.isspace() for c in endpoint)):
            return False
        hosts = HOSTS.get(channel, set())
        if channel in ("BARK", "CUSTOM_WEBHOOK"):
            hosts = hosts | {h.strip().lower() for h in get_settings().webhook_hosts.split(",") if h.strip()}
        return url.hostname.lower() in hosts
    except ValueError:
        return False


def _subscribed(sub: PushSubscription, signal: RuleSignal, strategy: str, now: datetime) -> bool:
    if not sub.is_active or (strategy and sub.strategy not in (strategy, "both")):
        return False
    levels = json.loads(sub.sub_levels_json)
    if levels.get(signal.level) is not True:
        return False
    if signal.level == "NEWS":
        if sub.important_only and not signal.important:
            return False
        # Only shared headlines are filtered. Announcements and strategy alerts use account scope.
        if not strategy and sub.news_keywords_json:
            terms = json.loads(sub.news_keywords_json)
            text = unicodedata.normalize("NFKC", signal.title + "\n" + signal.body).lower()
            if terms and not any(unicodedata.normalize("NFKC", term).lower() in text for term in terms):
                return False
    if signal.level == "P0" or not sub.dnd_enabled:
        return True
    start, end, hm = sub.dnd_start, sub.dnd_end, now.strftime("%H:%M")
    return not (start <= hm < end if start <= end else hm >= start or hm < end)


def _utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def time_for_fund(now: datetime, slot: str) -> bool:
    if not slot or now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return "09:30" <= hm <= "11:31" or "13:00" <= hm <= "15:20"


class PushService:
    """Persist receipts and the external outbox together, then notify the correct sessions."""

    def __init__(self) -> None:
        settings = get_settings()
        self.vapid_public_key = settings.vapid_public_key
        self.vapid_private_key = settings.vapid_private_key
        self.vapid_subject = settings.vapid_subject

    async def news(self, event: NewsEvent) -> None:
        signal = RuleSignal(
            level="NEWS", stock_code=event.stock_code, stock_name=event.stock_name,
            title=event.title[:240], body=(event.summary or event.title)[:460],
            source_footer=f"{event.source_name} · {event.published_at:%m-%d %H:%M}",
            target_url=f"/news?event={event.id}", signal_type="NEWS", event_key=f"news:{event.id}",
            important=bool(event.important),
        )
        expires = (event.published_at.replace(tzinfo=MARKET_TIMEZONE).astimezone(timezone.utc)
                   + timedelta(minutes=5)).replace(tzinfo=None)
        strategy = "short" if event.priority == 1 else ""
        if strategy:
            audience = await recipients("stocks", etf_board.plan_day())
        else:
            audience = grants() if signal.important else await recipients("subscriptions")
        for grant in audience:
            access = Access(grant)
            if not access.allows(strategy, "subscribe"):
                continue
            if strategy:
                async with scoped_session(access) as session:
                    if event.stock_code not in await watched_codes(session):
                        continue
            await self.dispatch_signal(signal, access, strategy, expires=expires)

    async def funds(self, board: dict) -> None:
        now = datetime.now(MARKET_TIMEZONE)
        if (board["stale"] or board["date"] != now.date().isoformat()
                or not time_for_fund(now, board["slot"])):
            return
        by_symbol = {r["thscode"]: r for r in board["items"]}
        for grant in await recipients("funds"):
            access = Access(grant)
            if not access.allows("long", "subscribe"):
                continue
            async with scoped_session(access) as db:
                watches = (await db.scalars(select(EtfWatch))).all()
            for watch in watches:
                row = by_symbol.get(watch.symbol)
                if not row or row["price"] is None:
                    continue
                triggers = []
                if row["pct"] is not None and abs(row["pct"]) >= watch.move_pct:
                    triggers.append(("move", f"涨跌 {row['pct']:+.2f}%"))
                if row["ratio"] is not None and row["ratio"] >= watch.volume_ratio:
                    triggers.append(("volume", f"同刻成交额为前一交易日的 {row['ratio']:.2f} 倍"))
                for kind, body in triggers:
                    await self.dispatch_signal(RuleSignal(
                        level="ETF", stock_code=watch.symbol, stock_name=row["name"],
                        title=f"{row['name']} · 自选提醒", body=body, source_footer=f"{row['source']} · {board['slot']}",
                        target_url=f"/etf?code={watch.symbol}", signal_type="ETF",
                        event_key=f"etf:{board['date']}:{watch.symbol}:{kind}",
                    ), access, "long")

    async def opt_in_updates(self, events: list[tuple[RuleSignal, datetime]], strategy: str) -> None:
        if not events:
            return
        for grant in await recipients("subscriptions"):
            access = Access(grant)
            if not access.allows(strategy, "subscribe"):
                continue
            async with scoped_session(access) as db:
                # Explicit opt-in only. Old subscriptions and default inboxes stay unchanged.
                query = select(PushSubscription).where(PushSubscription.is_active.is_(True))
                if strategy:
                    query = query.where(PushSubscription.strategy.in_([strategy, "both"]))
                subs = (await db.scalars(query)).all()
                levels = {level for s in subs for level, value in json.loads(s.sub_levels_json).items() if value is True}
                if not any(signal.level in levels for signal, _ in events):
                    continue
                already = set(await db.scalars(select(AlertHistory.event_key).where(
                    AlertHistory.event_key.in_([signal.event_key for signal, _ in events])
                )))
            for signal, expiration in events:
                if signal.level in levels and signal.event_key not in already:
                    if signal.level == "FEED" and not feed_health.current(signal.event_key):
                        continue
                    await self.dispatch_signal(signal, access, strategy, expires=expiration)

    async def enqueue(self, signal: RuleSignal, account: str | None = None) -> None:
        if signal.suppressed_by_p0 or poll_mode_for(datetime.now(MARKET_TIMEZONE)) != "fast":
            return
        if not account and signal.level != "P0":
            return
        for grant in grants():
            access = Access(grant)
            if (not account or access.account == account) and access.allows("short", "subscribe"):
                await self.dispatch_signal(signal, access, "short")

    async def dispatch_signal(self, signal: RuleSignal, access: Access, strategy: str,
                              *, inbox_only: bool = False, expires: datetime | None = None) -> dict[str, Any]:
        now = datetime.now(MARKET_TIMEZONE)
        if (not access.allows(strategy, "subscribe") or signal.suppressed_by_p0
                or (signal.level.startswith("P") and poll_mode_for(now) != "fast")):
            return {"status": "SUPPRESSED", "channels": []}
        stamp = _utc()
        if expires is not None and expires <= stamp:
            return {"status": "EXPIRED", "channels": []}
        async with scoped_session(access) as session:
            subs = (await session.scalars(select(PushSubscription))).all()
            inbox_sub = next((s for s in subs if s.channel_type == "INBOX"), None)
            inbox = inbox_only or (_subscribed(inbox_sub, signal, strategy, now) if inbox_sub else signal.important)
            external = [s for s in subs if not inbox_only and get_settings().external_push_enabled and not public_workspace()
                        and s.channel_type != "INBOX" and _subscribed(s, signal, strategy, now)
                        and allowed_endpoint(s.channel_type, s.endpoint)]
            if not inbox and not external:
                return {"status": "FILTERED", "channels": []}
            channels = ["站内"] if inbox else []
            record = AlertHistory(
                event_key=signal.event_key or None, important=signal.important, in_inbox=inbox,
                strategy=strategy or "shared", level=signal.level,
                stock_code=signal.stock_code, stock_name=signal.stock_name, title=signal.title, body=signal.body,
                source_footer=signal.source_footer, target_url=signal.target_url, created_at=stamp,
                channel_summary="、".join(channels), delivery_status="PENDING" if external else "INBOX",
            )
            session.add(record)
            try:
                await session.flush()
                for sub in external:
                    session.add(PushDelivery(
                        subscription_id=sub.id, alert_id=record.id, next_try=stamp,
                        endpoint_digest=hashlib.sha256(sub.endpoint.encode()).hexdigest(),
                        expires_at=expires or stamp + timedelta(seconds=300 if signal.level in {"NEWS", "ETF"} else 60),
                    ))
                await session.commit()
            except IntegrityError:
                await session.rollback()
                if signal.event_key and await session.scalar(select(AlertHistory.id).where(AlertHistory.event_key == signal.event_key)):
                    return {"status": "DUPLICATE", "channels": []}
                raise
            if inbox:
                await ws_manager.broadcast("alert", {
                    "id": record.id, "level": signal.level, "title": signal.title, "body": signal.body,
                    "source_footer": signal.source_footer, "target_url": signal.target_url,
                    "timestamp": stamp.replace(tzinfo=timezone.utc).isoformat(),
                }, recipient=access, strategy=strategy)
            return {"status": record.delivery_status, "alert_id": record.id, "channels": channels, "errors": []}

    async def drain(self) -> None:
        """One scheduler worker. Re-read permissions, subscription state and expiry on every attempt."""
        if public_workspace() or not get_settings().external_push_enabled:
            return
        for grant in grants():
            access = Access(grant)
            if not access.allows(action="subscribe"):
                continue
            async with scoped_session(access) as db:
                ids = (await db.scalars(select(PushDelivery.id).where(
                    PushDelivery.status == "pending", PushDelivery.next_try <= _utc(),
                ).order_by(PushDelivery.id).limit(20))).all()
            for task in ids:
                await self._attempt(access, task)

    async def _attempt(self, access: Access, task: int) -> None:
        async with scoped_session(access) as db:
            job = await db.get(PushDelivery, task)
            if not job or job.status != "pending":
                return
            record = await db.get(AlertHistory, job.alert_id)
            if not record:
                job.status = "expired"
                await db.commit()
                return
            sub = await db.get(PushSubscription, job.subscription_id)
            now = datetime.now(MARKET_TIMEZONE)
            strategy = "" if record.strategy == "shared" else record.strategy
            signal = RuleSignal(
                level=record.level, stock_code=record.stock_code, stock_name=record.stock_name,
                title=record.title, body=record.body, source_footer=record.source_footer, target_url=record.target_url,
                event_key=f"zhunban-{job.id}", important=record.level != "NEWS" or record.important,
            )
            if (not access.allows(strategy, "subscribe") or not sub or not _subscribed(sub, signal, strategy, now)
                    or not allowed_endpoint(sub.channel_type, sub.endpoint) or job.expires_at <= _utc()
                    or job.endpoint_digest != hashlib.sha256(sub.endpoint.encode()).hexdigest()
                    or (record.level == "FEED" and not feed_health.current(record.event_key))
                    or (record.level.startswith("P") and poll_mode_for(now) != "fast")):
                job.status = "expired"
            else:
                job.attempts += 1
                ok, error, gone = await self._deliver_once(sub, signal)
                if ok:
                    job.status = "sent"
                    record.channel_summary = (record.channel_summary + " " + sub.channel_type).strip()[:128]
                else:
                    if gone:
                        sub.is_active = False
                    record.error_detail = error
                    if gone or job.attempts >= 3:
                        job.status = "failed"
                    else:
                        job.next_try = _utc() + timedelta(seconds=5 * 2 ** (job.attempts - 1))
            await db.flush()
            statuses = set(await db.scalars(select(PushDelivery.status).where(PushDelivery.alert_id == record.id)))
            record.delivery_status = ("PENDING" if "pending" in statuses else "DELIVERED" if statuses == {"sent"}
                                      else "PARTIAL" if "sent" in statuses else "EXPIRED" if statuses == {"expired"} else "FAILED")
            if record.delivery_status == "DELIVERED":
                record.error_detail = None
            await db.commit()

    async def _deliver_once(
        self, sub: PushSubscription, signal: RuleSignal
    ) -> tuple[bool, Optional[str], bool]:
        if sub.channel_type == "WEBPUSH":
            if not sub.p256dh or not sub.auth:
                return False, "Missing p256dh/auth keys", False
            payload = json.dumps(
                {
                    "level": signal.level,
                    "title": signal.title,
                    "body": f"{signal.body}\n{signal.source_footer}",
                    "tag": f"zhunban-{signal.level}-{signal.stock_code or 'market'}",
                    "target_url": signal.target_url,
                    "requireInteraction": signal.level in ("P0", "P1", "P2"),
                },
                ensure_ascii=False,
            )
            sub_info = {
                "endpoint": sub.endpoint,
                "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
            }
            try:
                await asyncio.to_thread(
                    webpush,
                    subscription_info=sub_info,
                    data=payload,
                    vapid_private_key=self.vapid_private_key,
                    vapid_claims={"sub": self.vapid_subject},
                    timeout=5,
                )
                return True, None, False
            except WebPushException as exc:
                status_code = exc.response.status_code if exc.response is not None else 0
                if status_code in (404, 410):
                    return False, f"HTTP {status_code} Gone", True
                return False, type(exc).__name__, False
            except Exception as exc:
                return False, type(exc).__name__, False

        # Webhook channels: WECOM / DINGTALK / FEISHU / BARK / CUSTOM_WEBHOOK
        full_text = f"{signal.title}\n{signal.body}\n{signal.source_footer}"
        body_json: dict[str, Any]
        if sub.channel_type == "WECOM":
            body_json = {"msgtype": "text", "text": {"content": full_text}}
        elif sub.channel_type == "DINGTALK":
            body_json = {"msgtype": "text", "text": {"content": full_text}}
        elif sub.channel_type == "FEISHU":
            body_json = {"msg_type": "text", "content": {"text": full_text}}
        elif sub.channel_type == "BARK":
            body_json = {
                "title": signal.title,
                "body": f"{signal.body}\n{signal.source_footer}",
                "group": "准板",
                "level": "timeSensitive" if signal.level in ("P0", "P1", "P2") else "active",
            }
        else:
            body_json = {
                "level": signal.level,
                "title": signal.title,
                "body": signal.body,
                "source_footer": signal.source_footer,
                "target_url": signal.target_url,
            }

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(sub.endpoint, json=body_json, headers={"Idempotency-Key": signal.event_key})
                if 200 <= resp.status_code < 300:
                    return True, None, False
                if resp.status_code in (404, 410):
                    return False, f"HTTP {resp.status_code}", True
                return False, f"HTTP {resp.status_code}", False
        except Exception as exc:
            return False, type(exc).__name__, False


push_service = PushService()
