from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy import Connection, event, inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, with_loader_criteria

from app.access import Access, current_access
from app.config import get_settings
from app.db.models import AccountRow, Base, MemberRow

settings = get_settings()
engine = create_async_engine(settings.async_database_url, echo=False, pool_pre_ping=True, hide_parameters=True)


class ScopedSession(Session):
    """Restrict ORM reads, updates and deletes, including Session.get by primary key."""


@event.listens_for(ScopedSession, "do_orm_execute")
def _scope(query):
    if not query.is_orm_statement or query.is_insert:
        return
    access = query.session.info.get("access", Access())
    account = access.account
    member = access.user
    query.statement = query.statement.options(
        with_loader_criteria(AccountRow, lambda cls: cls.account_id == account, include_aliases=True),
        with_loader_criteria(MemberRow, lambda cls: cls.member_id == member, include_aliases=True),
    )


@event.listens_for(ScopedSession, "before_flush")
def _assign_owner(session, *_):
    access = session.info.get("access", Access())
    for obj in session.new | session.dirty | session.deleted:
        if isinstance(obj, AccountRow):
            if not access.account or obj.account_id not in (None, access.account):
                raise PermissionError("无权写入该账户")
            obj.account_id = access.account
        if isinstance(obj, MemberRow):
            if not access.user or obj.member_id not in (None, access.user):
                raise PermissionError("无权写入该用户")
            obj.member_id = access.user


AsyncSessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, sync_session_class=ScopedSession,
                                       expire_on_commit=False, autoflush=False)


def scoped_session(access: Access | None = None) -> AsyncSession:
    return AsyncSessionLocal(info={"access": access or current_access.get()})


def _prepare_schema(conn: Connection) -> None:
    """Add nullable metadata only. Never grant access to, delete or rewrite pre-merge records."""
    inspector = inspect(conn)
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing = {col["name"] for col in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing or column.name not in {
                "account_id", "member_id", "strategy", "important_only", "external_id", "important",
                "origins_json", "event_key", "endpoint_digest", "news_keywords_json", "in_inbox", "read_at",
            }:
                continue
            sql_type = column.type.compile(dialect=conn.dialect)
            conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {sql_type}"))
    Base.metadata.create_all(conn)
    conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_alert_member_event "
                      "ON alert_history(account_id, member_id, event_key)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_alert_member_unread "
                      "ON alert_history(account_id, member_id, read_at, id)"))


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(_prepare_schema)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with scoped_session() as session:
        yield session
