from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta
from html import unescape
import re
from urllib.parse import quote, urlparse
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access import Access
from app.db.scheduled import recipients
from app.db.session import scoped_session
from app.db.models import NewsDispatch, NewsEvent, NewsIdentity, Position, WatchlistPlan
from app.services import feed_health
from app.services.data_sources import Provider, recent_event
from app.services.transport import provider_tls
from app.services.feed_health import EAST, JIN10, SINA
from app.services.fuyao import SHANGHAI
from app.services.product_shadow import shadow
from app.services.etf_board import etf_board
from app.services.adapters import (
    fetch_eastmoney_fast_news,
    fetch_eastmoney_stock_announcements,
)

logger = logging.getLogger(__name__)

RISK_KEYWORDS: list[tuple[str, str]] = [
    ("减持", "股东减持"),
    ("问询函", "交易所问询"),
    ("关注函", "监管关注"),
    ("立案调查", "立案调查"),
    ("立案", "立案风险"),
    ("业绩预亏", "业绩暴雷"),
    ("预亏", "业绩预亏"),
    ("异常波动", "异动提示"),
    ("停牌核查", "停牌风险"),
    ("退市风险", "退市警示"),
]


def detect_risk_tags(title: str, summary: str = "") -> list[str]:
    text = f"{title} {summary}"
    tags: list[str] = []
    for kw, label in RISK_KEYWORDS:
        if kw in text and label not in tags:
            tags.append(label)
    return tags


def make_dedup_hash(stock_code: str | None, title: str) -> str:
    raw = f"{stock_code or 'MARKET'}:{title.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


_sync_lock = asyncio.Lock()
ANNOUNCEMENT = "东方财富公告中心"


def _plain(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", value)).split())


async def fetch_jin10(client: httpx.AsyncClient) -> list[dict]:
    """Hive's Jin10 parser. Keep Beijing publication times, provider IDs and importance."""
    try:
        r = await client.get("https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1",
                             headers={"x-app-id": "bVBF4FyRTn5NJF5n", "x-version": "1.0.0",
                                      "referer": "https://www.jin10.com/", "accept": "application/json"},
                             timeout=6)
        r.raise_for_status()
        payload = r.json()
        if isinstance(payload, dict) and payload.get("status", payload.get("code", 200)) not in (0, 200):
            return []
        rows = payload if isinstance(payload, list) else payload.get("data", [])
        result = []
        for raw in rows:
            if not isinstance(raw, dict) or (raw.get("extras") or {}).get("ad"):
                continue
            data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
            content = _plain(data.get("content") or raw.get("content"))
            event_id = str(raw.get("id") or "").strip()
            if not event_id or len(event_id) > 128 or not content:
                continue
            try:
                stamp = datetime.fromisoformat(raw["time"])
                if stamp.tzinfo is not None:
                    stamp = stamp.astimezone(SHANGHAI).replace(tzinfo=None)
            except (KeyError, ValueError, TypeError):
                continue
            heading = re.match(r"【([^】]+)】", content)
            title = _plain(data.get("title") or raw.get("title")) or (heading[1] if heading else content)
            url = data.get("link") or raw.get("link") or ""
            if not isinstance(url, str) or not url.startswith("https://") or len(url) > 1024:
                url = "https://flash.jin10.com/detail/" + quote(event_id, safe="")
            result.append({"source_name": JIN10, "external_id": event_id, "published_at": stamp,
                           "origin_url": url, "title": title[:500], "summary": content[:4000],
                           "event_type": "CATALYST_NEWS", "important": raw.get("important") in (1, True)})
        return result
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return []


async def fetch_sina(client: httpx.AsyncClient) -> list[dict]:
    """Use the actual 7×24 article URL and publication time, never an edit or fetch time."""
    try:
        response = await client.get(
            "https://zhibo.sina.com.cn/api/zhibo/feed", params={"zhibo_id": 152, "page": 1, "page_size": 50},
            headers={"Referer": "https://finance.sina.com.cn/7x24/", "Accept": "application/json"}, timeout=6,
        )
        response.raise_for_status()
        result = response.json()["result"]
        if result["status"]["code"] != 0:
            return []
        raw = result["data"]["feed"]["list"]
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return []
    items = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict) or (str(entry.get("zhibo_id")) != "152"
                or str(entry.get("check_status")) != "1" or str(entry.get("is_delete")) != "0"
                or str(entry.get("type")) != "0" or str(entry.get("is_repeat")) == "1"):
            continue
        url = entry.get("docurl")
        if not isinstance(url, str) or not url.startswith("https://finance.sina.cn/7x24/") or len(url) > 1024:
            continue
        key = str(entry.get("id") or "")
        content = _plain(entry.get("rich_text"))
        if not content or not key.isdigit() or len(key) > 32:
            continue
        try:
            published = datetime.strptime(entry["create_time"], "%Y-%m-%d %H:%M:%S")
        except (KeyError, TypeError, ValueError):
            continue
        heading = re.match(r"【([^】]+)】", content)
        items.append({"source_name": SINA, "external_id": key, "published_at": published,
                      "origin_url": url, "title": (heading[1] if heading else content)[:500],
                      "summary": content[:4000], "event_type": "CATALYST_NEWS",
                      "important": str(entry.get("is_focus")) == "1"})
    return items


async def watched_codes(db: AsyncSession) -> set[str]:
    day = etf_board.plan_day()
    plans = await db.scalars(select(WatchlistPlan.stock_code).where(WatchlistPlan.trade_date == day))
    positions = await db.scalars(select(Position.stock_code).where(Position.status == "OPEN"))
    return {s for s in (*plans, *positions) if s}


def serialize_news(e: NewsEvent) -> dict:
    return {
        "id": e.id, "stock_code": e.stock_code, "stock_name": e.stock_name, "event_type": e.event_type,
        "risk_tags": json.loads(e.risk_tags_json or "[]"), "important": bool(e.important),
        "source_name": e.source_name, "published_at": e.published_at.replace(tzinfo=SHANGHAI).isoformat(),
        "title": e.title, "summary": e.summary, "origin_url": e.origin_url,
        "priority": e.priority, "origins": json.loads(e.origins_json or "[]"),
    }


async def _ingest(db: AsyncSession, raw: dict, now: datetime) -> tuple[NewsEvent, bool, bool] | None:
    source, external = raw["source_name"], raw["external_id"]
    stamp = raw["published_at"]
    if (not external or len(external) > 160 or not recent_event(
            stamp.replace(tzinfo=SHANGHAI), now.replace(tzinfo=SHANGHAI), future=timedelta(seconds=30))
            or not raw["origin_url"].startswith("https://") or not urlparse(raw["origin_url"]).netloc):
        return None
    headline = _plain(raw["title"])
    summary = _plain(raw.get("summary"))
    if not headline:
        return None
    is_ann = source == ANNOUNCEMENT
    tags = detect_risk_tags(headline, summary)
    important = bool(raw.get("important") or tags)
    # Same provider ID wins across polls. Only collapse exact, same-date headlines across sources.
    key = re.sub(r"\s+", "", headline).strip("【】。")
    dedup = make_dedup_hash(raw.get("stock_code") if is_ann else None, f"{stamp.date()}:{key}")
    item = await db.scalar(select(NewsEvent).where(NewsEvent.dedup_hash == dedup, NewsEvent.external_id.is_not(None)))
    observed = raw.get("observed_at") or now.replace(tzinfo=SHANGHAI)
    origin = {"name": source, "url": raw["origin_url"], "id": external,
              "published_at": stamp.replace(tzinfo=SHANGHAI).isoformat(),
              "observed_at": observed.isoformat(timespec="seconds")}
    promoted = False
    if item:
        promoted = important and not item.important
        origins = json.loads(item.origins_json)
        origins.append(origin)
        item.origins_json = json.dumps(origins, ensure_ascii=False)
        item.important = item.important or important
        if not item.summary and summary:
            item.summary = summary[:4000]
        if is_ann and tags:
            item.event_type = "ANNOUNCEMENT_RISK"
        item.risk_tags_json = json.dumps(list(dict.fromkeys(json.loads(item.risk_tags_json) + tags)), ensure_ascii=False)
        created = False
    else:
        item = NewsEvent(
            stock_code=raw.get("stock_code"), stock_name=raw.get("stock_name"),
            event_type="ANNOUNCEMENT_RISK" if is_ann and tags else "ANNOUNCEMENT" if is_ann else "CATALYST_NEWS",
            risk_tags_json=json.dumps(tags, ensure_ascii=False), important=important, source_name=source,
            published_at=stamp, title=headline[:512], summary=summary[:4000], external_id=external,
            origin_url=raw["origin_url"], origins_json=json.dumps([origin], ensure_ascii=False),
            priority=1 if is_ann else 2, dedup_hash=dedup,
        )
        db.add(item)
        created = True
    await db.flush()
    db.add(NewsIdentity(source=source, external_id=external, news_id=item.id))
    await db.flush()
    return item, created, promoted


async def _drain_news(session: AsyncSession) -> None:
    """Retry interrupted fan-out. Per-member receipt keys make a partial retry idempotent."""
    from app.services.push_service import push_service

    jobs = (await session.execute(select(NewsEvent, NewsDispatch.expires_at).join(
        NewsDispatch, NewsDispatch.news_id == NewsEvent.id,
    ).order_by(NewsEvent.important.desc(), NewsDispatch.expires_at))).all()
    # Do not hold a read transaction while a distinct member session writes a receipt.
    await session.commit()
    finished = []
    for event, expires in jobs:
        if expires > datetime.now(SHANGHAI).replace(tzinfo=None):
            try:
                await push_service.news(event)
            except Exception as exc:
                logger.warning("News receipt pending for %d: %s", event.id, type(exc).__name__)
                continue
        finished.append(event.id)
    if finished:
        await session.execute(delete(NewsDispatch).where(NewsDispatch.news_id.in_(finished)))
        await session.commit()


async def _notify_changed(changed: dict[int, NewsEvent], stamp: datetime) -> None:
    from app.services.ws_manager import ws_manager

    # Only unscoped public headlines can travel in a shared frame. Targeted announcements
    # still require a fresh account-scoped read, including after a watchlist changes.
    public = [e for e in changed.values() if e.priority == 2]
    if public:
        message = {"version": stamp.isoformat()}
        if len(public) <= 24 and all(e.external_id and e.event_type == "CATALYST_NEWS"
                                    and e.source_name in {EAST, SINA, JIN10} for e in public):
            items = [serialize_news(e) for e in public]
            if (all(o["name"] in {EAST, SINA, JIN10} for item in items for o in item["origins"])
                    and len(json.dumps(items, ensure_ascii=False).encode()) < 64 * 1024):
                message.update(items=items, sources=feed_health.view())
        await ws_manager.broadcast("news_changed", message)
    affected = {e.stock_code for e in changed.values() if e.priority == 1}
    if affected:
        interested = {}
        for grant in await recipients("stocks", etf_board.plan_day()):
            access = Access(grant)
            if access.account not in interested:
                async with scoped_session(access) as db:
                    interested[access.account] = bool(affected & await watched_codes(db))
            if interested[access.account]:
                await ws_manager.broadcast("news_changed", {"version": stamp.isoformat()},
                                           recipient=access, strategy="short")


async def _save_batch(session: AsyncSession, source: str, rows: list[dict], received: datetime) -> int:
    if not rows:
        feed_health.observe(source, [], received)
        return 0
    # Most rows recur in every poll. One indexed lookup per provider, not a DB round trip per article.
    seen = set(await session.scalars(select(NewsIdentity.external_id).where(
        NewsIdentity.source == source, NewsIdentity.external_id.in_([p["external_id"] for p in rows]),
    )))
    inserted = 0
    changed = {}
    pending = {}
    clock = received.replace(tzinfo=None)
    shadow_posted = None
    shadow_original_source = (shadow.enabled and source in feed_health.NAMES)
    for payload in sorted(rows, key=lambda x: x["published_at"]):
        if payload["source_name"] != source or payload["external_id"] in seen:
            continue
        payload["observed_at"] = received
        result = await _ingest(session, payload, clock)
        if result:
            event, created, promoted = result
            if shadow_original_source and shadow_posted is None:
                shadow_posted = payload["published_at"]
            seen.add(payload["external_id"])
            inserted += int(created)
            changed[event.id] = event
            deadline = event.published_at + timedelta(minutes=5)
            if (created or promoted) and clock < deadline:
                pending[event.id] = deadline
    for news_id, expires in pending.items():
        await session.merge(NewsDispatch(news_id=news_id, expires_at=expires))
    await session.commit()
    feed_health.observe(source, rows, received)
    if shadow_posted is not None:
        # Explicitly exclude issuer announcements sourced from watched holdings.
        provider = {EAST: Provider.EASTMONEY, JIN10: Provider.JIN10, SINA: Provider.SINA}.get(source)
        if provider:
            shadow.observe(shadow.public_news, provider, shadow_posted, received)
    if changed:
        await asyncio.gather(_notify_changed(changed, received), _drain_news(session))
    return inserted


async def sync_live_news_and_announcements(session: AsyncSession, codes: list[str]) -> dict:
    """Process each provider on arrival. Empty watchlists still collect all public feeds."""
    if _sync_lock.locked():
        return {"status": "syncing"}
    async with _sync_lock:
        await _drain_news(session)

        async def observed(source, fetch):
            try:
                rows = await fetch
            except Exception as exc:
                logger.warning("News source failed: %s %s", source, type(exc).__name__)
                rows = []
            return source, rows, datetime.now(SHANGHAI)

        stats = {"fetched_announcements": 0, "fetched_fast_news": 0, "inserted_announcements": 0, "inserted_fast_news": 0}
        async with httpx.AsyncClient(verify=provider_tls(), limits=httpx.Limits(max_connections=6)) as client:
            tasks = [asyncio.create_task(observed(EAST, fetch_eastmoney_fast_news(client, page_size=50))),
                     asyncio.create_task(observed(JIN10, fetch_jin10(client))),
                     asyncio.create_task(observed(SINA, fetch_sina(client)))]
            tasks.extend(asyncio.create_task(observed(
                ANNOUNCEMENT, fetch_eastmoney_stock_announcements(client, codes[i:i + 15], page_size=50),
            )) for i in range(0, len(codes), 15))
            try:
                for ready in asyncio.as_completed(tasks):
                    name, batch, received = await ready
                    if name == ANNOUNCEMENT:
                        batch = [row for row in batch if row["stock_code"] in codes]
                        kind = "announcements"
                    else:
                        kind = "fast_news"
                    stats["fetched_" + kind] += len(batch)
                    try:
                        stats["inserted_" + kind] += await _save_batch(session, name, batch, received)
                    except Exception as exc:
                        await session.rollback()
                        if name != ANNOUNCEMENT:
                            feed_health.observe(name, [], received)
                        logger.warning("Deferred news batch: %s %s", name, type(exc).__name__)
                        stats["status"] = "partial"
            finally:
                await asyncio.gather(*tasks, return_exceptions=True)
        await feed_health.persist()
        return stats
