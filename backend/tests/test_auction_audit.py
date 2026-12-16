"""Synthetic schedules, secrets and SQL only. No app lifespan, real workspace or network."""
import asyncio
from datetime import datetime, timedelta
import hashlib
import logging
import secrets
from unittest.mock import Mock

import httpx
from pydantic import SecretStr
import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine

from app import access, main
from app.api import auction_audit as api
from app.config import Settings
from app.db import auction_audit as audit
from app.db.models import AuctionLease, auction_audit_days as table
from app.db.session import _prepare_schema

PUBLIC = "/api/health/auction"
OPS = "/api/ops/auction"
AT = datetime(2026, 12, 16, 9, 25, tzinfo=audit.SHANGHAI)
DAY = AT.date()


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return AT.astimezone(tz)


@pytest_asyncio.fixture
async def db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(audit, "datetime", Clock)
    monkeypatch.setattr(audit, "engine", engine)
    async with engine.begin() as conn:
        await conn.run_sync(table.create)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_fixed_projection_no_auth_cookie_side_effects_or_query_options(db, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    key = secrets.token_urlsafe(32)
    digest = hashlib.sha256(key.encode()).hexdigest()
    headers = {"Authorization": "Bearer " + key}
    settings = Settings(_env_file=None, hithink_finance_api_key="", auction_audit_token_sha256="")
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    async with db.begin() as conn:
        await conn.execute(table.insert().values(trade_date=DAY, slots=5, no_scope=3, queued=9,
                                                 new_quotes=4, reused_book=1, fresh_ready=2))
    statements = []
    event.listen(db.sync_engine, "before_cursor_execute", lambda c, cur, sql, *args: statements.append(sql))
    forbidden = Mock(side_effect=AssertionError("a diagnostic must be passive"))
    for module, name in ((main, "auction_targets"), (main.market_service.auctions, "request"),
                         (access, "identify"), (access, "remember_browser")):
        monkeypatch.setattr(module, name, forbidden)
    app = main.create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        # No configuration, an invalid digest, an actual workspace cookie and
        # a valid signed-in session with short/write grants are all insufficient.
        denied = [await client.get(OPS), await client.get(OPS, headers=headers)]
        settings.auction_audit_token_sha256 = SecretStr("invalid")
        denied.append(await client.get(OPS, headers=headers))
        settings.auction_audit_token_sha256 = SecretStr(digest)
        grant = access.browser_grant(secrets.token_urlsafe(32))
        client.cookies.set(access.WORKSPACE, secrets.token_urlsafe(32))
        denied.append(await client.get(OPS))
        session = secrets.token_urlsafe(32)
        monkeypatch.setattr(access, "_sessions", {session: grant})
        monkeypatch.setattr(access, "public_workspace", lambda: False)
        client.cookies.set(access.COOKIE, session)
        denied.extend([
            await client.get(OPS),
            await client.get(OPS, headers={"Authorization": "Bearer " + session}),
            await client.get(OPS, headers={"Authorization": "Bearer " + digest}),
            await client.get(OPS, headers={"Authorization": "Bearer short"}),
            await client.get(OPS, headers=list(headers.items()) * 2),
            await client.get(OPS + "?token=ignored"),
        ])
        monkeypatch.setattr(api, "configured_grants", lambda: (grant.model_copy(update={"sha256": digest}),))
        denied.append(await client.get(OPS, headers=headers))  # Refuse a reused strategy credential.
        assert all(r.status_code == 403 and r.json() == {"detail": "Forbidden"} for r in denied)
        monkeypatch.setattr(api, "configured_grants", lambda: (grant,))
        for path in (PUBLIC, OPS):
            assert (await client.post(path, headers=headers)).status_code == 405
            assert (await client.get(path + "?date=2026-12-16", headers=headers)).status_code == 400
        assert not statements
        public = await client.get(PUBLIC)
        assert public.json() == {
            "source": "scheduled", "today": DAY.isoformat(), "timezone": "Asia/Shanghai",
            "slots_per_window": 15, "days": [{"date": DAY.isoformat(), "observed_slots": 2}],
        }
        assert (await client.get(PUBLIC, headers=headers)).content == public.content
        assert len(statements) == 2 and all("queued" not in q and "no_scope" not in q for q in statements)
        details = await client.get(OPS, headers=headers)
        counters = details.json()["days"][0]
        assert counters["no_scope"] == 3 and counters["fresh_quotes"] == 3 and counters["fresh_ready"] == 2
        assert (await client.get(OPS, headers=headers)).content == details.content
        denied.append(await client.get(OPS))
        assert denied[-1].status_code == 403
        assert len(statements) == 4
        assert all(q.startswith("SELECT") and "FROM auction_audit_days" in q for q in statements)
        forbidden.assert_not_called()
        for r in [public, details, *denied]:
            assert r.headers["cache-control"] == "private, no-store" and "set-cookie" not in r.headers
            assert "Authorization" in r.headers["vary"] and "Cookie" in r.headers["vary"]
            for secret in (key, digest, session, grant.account):
                assert secret not in r.text and secret not in caplog.text


@pytest.mark.asyncio
async def test_restart_migration_retention_and_public_independence(tmp_path, monkeypatch):
    url = "sqlite+aiosqlite:///" + str(tmp_path / "audit.db")
    db = create_async_engine(url)
    monkeypatch.setattr(audit, "datetime", Clock)
    monkeypatch.setattr(audit, "engine", db)
    async with db.begin() as conn:
        await conn.run_sync(AuctionLease.__table__.create)
        await conn.execute(AuctionLease.__table__.insert().values(
            account_id="unrelated-fixture", trade_date=DAY, expires_at=AT.replace(tzinfo=None)))
        await conn.run_sync(_prepare_schema)
        await conn.run_sync(_prepare_schema)
    assert (await audit.summary(operator=False))["days"] == []
    writers = [audit.AuctionAudit(), audit.AuctionAudit()]
    for writer in writers:
        writer.enabled = True
        for n in range(15):
            writer.heartbeat(AT + timedelta(seconds=20 * n))
        writer.heartbeat(AT - timedelta(seconds=1))
        writer.heartbeat(AT + timedelta(minutes=5))
        writer.heartbeat(AT + timedelta(days=3))  # Saturday
        writer.add(DAY, no_pending=1)
    await asyncio.gather(*(writer.stop() for writer in writers))
    public = await audit.summary(operator=False)
    assert public["days"] == [{"date": DAY.isoformat(), "observed_slots": 15}]
    assert (await audit.summary(operator=True))["days"][0]["no_pending"] == 2
    async with db.begin() as conn:
        await conn.execute(table.update().values(no_scope=17, dispatches=42, new_quotes=5))
        await conn.execute(table.insert().values(trade_date=DAY - timedelta(days=1), finished=1))
    assert await audit.summary(operator=False) == public
    await db.dispose()
    db = create_async_engine(url)
    monkeypatch.setattr(audit, "engine", db)
    try:
        assert await audit.summary(operator=False) == public
        async with db.begin() as conn:
            for age in (*range(2, 10), -1):
                await conn.execute(table.insert().values(trade_date=DAY - timedelta(days=age), slots=1))
        expected = [(DAY - timedelta(days=n)).isoformat() for n in range(7)]
        assert [r["date"] for r in (await audit.summary(operator=True))["days"]] == expected
        assert [r["date"] for r in (await audit.summary(operator=False))["days"]] == [expected[0], *expected[2:]]
        await audit.prune()
        async with db.connect() as conn:
            dates = (await conn.scalars(select(table.c.trade_date))).all()
            assert min(dates) == DAY - timedelta(days=6)
            assert await conn.scalar(select(AuctionLease.account_id)) == "unrelated-fixture"
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_fail_closed_without_exposing_exceptions_or_blocking_scheduler(monkeypatch, caplog):
    broken = Mock()
    broken.begin.side_effect = broken.connect.side_effect = RuntimeError("private-payload")
    monkeypatch.setattr(audit, "engine", broken)
    writer = audit.AuctionAudit()
    writer.enabled = True
    writer.add(DAY, unrecognized=1)
    writer.heartbeat(AT)
    await writer.stop()
    await audit.prune()
    assert "outcome=dropped" in caplog.text and "outcome=write_error" in caplog.text
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.create_app()), base_url="https://test") as c:
        assert (await c.get(OPS)).status_code == 403
        broken.connect.assert_not_called()
        r = await c.get(PUBLIC)
        assert r.status_code == 503 and r.json() == {"detail": "Unavailable"}
        assert "private-payload" not in caplog.text


def test_postgres_daily_merge_uses_atomic_or_and_add():
    stmt = audit._upsert("postgresql", DAY, {"slots": 1, "queued": 2})
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (trade_date) DO UPDATE" in sql
    assert "auction_audit_days.slots | excluded.slots" in sql
    assert "auction_audit_days.queued + excluded.queued" in sql
