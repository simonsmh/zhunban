from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException, webpush
from sqlalchemy import select

from app.config import get_settings
from app.db.models import AlertHistory, PushSubscription
from app.db.session import AsyncSessionLocal
from app.engine.rules import RuleSignal
from app.services.market_data import MARKET_TIMEZONE, poll_mode_for
from app.services.ws_manager import ws_manager

logger = logging.getLogger(__name__)


def _generate_ephemeral_vapid_keys() -> tuple[str, str]:
    """Generate a valid P-256 VAPID keypair in memory for local dev when env vars are unset."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    pub_b64 = base64.urlsafe_b64encode(pub_bytes).rstrip(b"=").decode("ascii")
    return pub_b64, priv_pem


class PushService:
    """
    Web Push (VAPID) + Multi-Channel Webhook asynchronous delivery queue.
    - Exponential backoff retry (3 attempts)
    - Automatic 410/404 subscription cleanup
    - Full audit logging into alert_history
    """

    def __init__(self) -> None:
        settings = get_settings()
        if settings.vapid_public_key and settings.vapid_private_key:
            self.vapid_public_key = settings.vapid_public_key
            self.vapid_private_key = settings.vapid_private_key
        else:
            self.vapid_public_key, self.vapid_private_key = _generate_ephemeral_vapid_keys()
        self.vapid_subject = settings.vapid_subject
        self._queue: asyncio.Queue[RuleSignal] = asyncio.Queue(maxsize=256)
        self._worker_task: Optional[asyncio.Task[None]] = None

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._consume_loop())

    async def stop(self) -> None:
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass

    async def enqueue(self, signal: RuleSignal) -> None:
        try:
            self._queue.put_nowait(signal)
        except asyncio.QueueFull:
            logger.warning("Push queue full; dropping oldest signal")

    async def _consume_loop(self) -> None:
        while True:
            signal = await self._queue.get()
            try:
                await self.dispatch_signal(signal)
            except Exception as exc:
                logger.exception("Failed dispatching signal %s: %s", signal.title, exc)
            finally:
                self._queue.task_done()

    def _is_in_dnd(self, sub: PushSubscription, level: str) -> bool:
        if level == "P0" or not sub.dnd_enabled:
            return False
        now_hm = datetime.now(MARKET_TIMEZONE).strftime("%H:%M")
        start = sub.dnd_start or "15:05"
        end = sub.dnd_end or "09:15"
        if start > end:
            return now_hm >= start or now_hm <= end
        return start <= now_hm <= end

    async def dispatch_signal(self, signal: RuleSignal) -> dict[str, Any]:
        now = datetime.now(MARKET_TIMEZONE)
        is_test = signal.signal_type == "TEST_PUSH"
        if not is_test and poll_mode_for(now) != "fast":
            return {"alert_id": None, "channels": [], "errors": [], "status": "OFF_HOURS"}

        started_at = now.astimezone(timezone.utc)
        ws_payload = {
            "level": signal.level,
            "stock_code": signal.stock_code,
            "stock_name": signal.stock_name,
            "title": signal.title,
            "body": signal.body,
            "source_footer": signal.source_footer,
            "target_url": signal.target_url,
            "timestamp": started_at.isoformat(),
        }
        await ws_manager.broadcast("alert", ws_payload)

        channels_sent: list[str] = ["WebSocket"]
        errors: list[str] = []

        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(PushSubscription).where(PushSubscription.is_active.is_(True))
            )
            subs = list(result.scalars().all())

            for sub in subs:
                try:
                    levels = json.loads(sub.sub_levels_json or "{}")
                except Exception:
                    levels = {"P0": True, "P1": True, "P2": True, "P3": True, "NEWS": True}

                if not levels.get(signal.level, True):
                    continue
                if not is_test and self._is_in_dnd(sub, signal.level):
                    continue

                ok, err, gone = await self._deliver_with_retry(sub, signal)
                if ok:
                    channels_sent.append(f"{sub.channel_type}({sub.device_label})")
                elif err is not None:
                    errors.append(f"{sub.device_label}: {err}")
                    if gone:
                        sub.is_active = False
                        logger.info("Deactivated expired push subscription id=%s (410/404)", sub.id)

            status = "SUPPRESSED_P0" if signal.suppressed_by_p0 else ("FAILED" if errors and len(channels_sent) == 1 else "DELIVERED")
            record = AlertHistory(
                level=signal.level,
                stock_code=signal.stock_code,
                stock_name=signal.stock_name,
                title=signal.title,
                body=signal.body,
                source_footer=signal.source_footer,
                target_url=signal.target_url,
                channel_summary=", ".join(channels_sent),
                delivery_status=status,
                error_detail="; ".join(errors) if errors else None,
                # The existing timestamp column stores UTC without a timezone offset.
                created_at=started_at.replace(tzinfo=None),
            )
            session.add(record)
            await session.commit()
            await session.refresh(record)

        return {
            "alert_id": record.id,
            "channels": channels_sent,
            "errors": errors,
            "status": status,
        }

    async def _deliver_with_retry(
        self, sub: PushSubscription, signal: RuleSignal
    ) -> tuple[bool, Optional[str], bool]:
        """Exponential backoff retry up to 3 attempts."""
        last_err: Optional[str] = None
        for attempt in range(3):
            if signal.signal_type != "TEST_PUSH" and poll_mode_for(datetime.now(MARKET_TIMEZONE)) != "fast":
                return False, last_err, False
            ok, err, gone = await self._deliver_once(sub, signal)
            if ok or gone:
                return ok, err, gone
            last_err = err
            if attempt < 2:
                await asyncio.sleep(0.5 * (2**attempt))
        return False, last_err, False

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
                return False, str(exc), False
            except Exception as exc:
                return False, str(exc), False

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
                "group": "短线台",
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
                resp = await client.post(sub.endpoint, json=body_json)
                if 200 <= resp.status_code < 300:
                    return True, None, False
                if resp.status_code in (404, 410):
                    return False, f"HTTP {resp.status_code}", True
                return False, f"HTTP {resp.status_code}: {resp.text[:120]}", False
        except Exception as exc:
            return False, str(exc), False


push_service = PushService()
