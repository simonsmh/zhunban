from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import NewsEvent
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


async def upsert_news_event(session: AsyncSession, payload: dict[str, Any]) -> bool:
    """
    Insert or upgrade news event following priority deduplication:
    1 = 法定公告 (巨潮/交易所/东财公告) > 2 = 权威快讯 (东财/财联社) > 3 = 社区
    """
    dedup = make_dedup_hash(payload.get("stock_code"), payload["title"])
    existing = await session.scalar(select(NewsEvent).where(NewsEvent.dedup_hash == dedup))
    if existing:
        if payload.get("priority", 2) < existing.priority:
            existing.source_name = payload["source_name"]
            existing.origin_url = payload["origin_url"]
            existing.priority = payload["priority"]
            await session.commit()
        return False

    tags = payload.get("risk_tags") or detect_risk_tags(payload["title"], payload.get("summary", ""))
    ev = NewsEvent(
        stock_code=payload.get("stock_code"),
        stock_name=payload.get("stock_name"),
        event_type=payload["event_type"],
        risk_tags_json=json.dumps(tags, ensure_ascii=False),
        source_name=payload["source_name"],
        published_at=payload["published_at"],
        title=payload["title"],
        summary=payload.get("summary"),
        origin_url=payload["origin_url"],
        priority=payload.get("priority", 2),
        dedup_hash=dedup,
    )
    session.add(ev)
    await session.commit()
    return True


async def sync_live_news_and_announcements(
    session: AsyncSession, watched_codes: list[str]
) -> dict[str, int]:
    """Pull live EastMoney company announcements for watched stocks + 7x24 fast news."""
    inserted_ann = 0
    inserted_news = 0

    async with httpx.AsyncClient(follow_redirects=True) as client:
        ann_task = fetch_eastmoney_stock_announcements(client, watched_codes, page_size=10)
        news_task = fetch_eastmoney_fast_news(client, page_size=10)
        announcements, fast_news = await asyncio.gather(ann_task, news_task)

    for ann in announcements:
        tags = detect_risk_tags(ann["title"], ann.get("summary", ""))
        ann["risk_tags"] = tags
        ann["event_type"] = "ANNOUNCEMENT_RISK" if tags else "CATALYST_NEWS"
        if await upsert_news_event(session, ann):
            inserted_ann += 1

    for fn in fast_news:
        if await upsert_news_event(session, fn):
            inserted_news += 1

    return {
        "fetched_announcements": len(announcements),
        "fetched_fast_news": len(fast_news),
        "inserted_announcements": inserted_ann,
        "inserted_fast_news": inserted_news,
    }


async def seed_initial_news(session: AsyncSession) -> None:
    """Seed realistic traceable announcements & catalyst news (100% with 4 provenance fields)."""
    now = datetime.now()
    items = [
        {
            "stock_code": "002261",
            "stock_name": "拓维信息",
            "event_type": "ANNOUNCEMENT_RISK",
            "source_name": "巨潮资讯网（法定披露）",
            "published_at": now - timedelta(hours=2, minutes=15),
            "title": "拓维信息：关于持股5%以上股东减持股份预披露及股票交易异常波动公告",
            "summary": "持股5%以上股东拟在未来3个月内通过集中竞价减持不超过总股本1%；公司连续三个交易日收盘价格涨幅偏离值累计超20%，提示交易风险。",
            "origin_url": "https://www.cninfo.com.cn/new/disclosure/stock?stockCode=002261",
            "priority": 1,
        },
        {
            "stock_code": "603019",
            "stock_name": "中科曙光",
            "event_type": "ANNOUNCEMENT_RISK",
            "source_name": "东方财富公告中心",
            "published_at": now - timedelta(hours=3, minutes=40),
            "title": "中科曙光：关于收到上海证券交易所监管问询函的公告",
            "summary": "上交所就公司近期算力业务收入确认及关联交易事项下发问询函，要求5个交易日内书面回复并披露。",
            "origin_url": "https://data.eastmoney.com/notices/stock/603019.html",
            "priority": 1,
        },
        {
            "stock_code": "000603",
            "stock_name": "盛达资源",
            "event_type": "CATALYST_NEWS",
            "source_name": "东方财富 7×24 快讯",
            "published_at": now - timedelta(minutes=28),
            "title": "现货白银突破关键压力位，有色金属板块盘中异动拉升，盛达资源领涨封板",
            "summary": "国际银价走强带动国内有色板块资金回流，盛达资源换手充分并获主力资金净流入超2.1亿元。",
            "origin_url": "https://kuaixun.eastmoney.com/",
            "priority": 2,
        },
        {
            "stock_code": "002472",
            "stock_name": "双环传动",
            "event_type": "CATALYST_NEWS",
            "source_name": "财联社电报",
            "published_at": now - timedelta(minutes=45),
            "title": "【人形机器人产业链催化】多家头部厂商披露年底量产节点，精密减速器核心标的批量涨停",
            "summary": "人形机器人板块今日涨停家数已达13家，位居全市场概念板块第一，双环传动晋级5连板打开空间高度。",
            "origin_url": "https://www.cls.cn/telegraph",
            "priority": 2,
        },
        {
            "stock_code": "603728",
            "stock_name": "鸣志电器",
            "event_type": "LIMIT_UP_REASON",
            "source_name": "东方财富涨停复盘",
            "published_at": now - timedelta(hours=1, minutes=10),
            "title": "鸣志电器涨停归因：空心杯电机+人形机器人核心供应商，机构与游资合力封板",
            "summary": "所属人形机器人主线板块强共振，昨日龙虎榜显示一线游资与深股通席位净买入超1.4亿元。",
            "origin_url": "https://quote.eastmoney.com/sh603728.html",
            "priority": 2,
        },
        {
            "stock_code": "002195",
            "stock_name": "岩山科技",
            "event_type": "ANNOUNCEMENT_RISK",
            "source_name": "巨潮资讯网（法定披露）",
            "published_at": now - timedelta(hours=5, minutes=20),
            "title": "岩山科技：关于股票交易严重异常波动暨可能触发停牌核查的风险提示公告",
            "summary": "若后续股价继续非理性上涨，公司将依据深交所相关规定申请停牌核查，提醒投资者注意高位回调风险。",
            "origin_url": "https://www.cninfo.com.cn/new/disclosure/stock?stockCode=002195",
            "priority": 1,
        },
    ]
    for item in items:
        await upsert_news_event(session, item)
