"""Session and strategy grants for the single-worker application.

Secrets stay server-side. Browser sessions are opaque, HttpOnly, expiring, revocable,
and never placed in URLs. Market data can be public, personal data cannot.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import hmac
import re
import secrets
from typing import Annotated, Literal

from cachetools import TTLCache
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter
from starlette.requests import HTTPConnection

from app.config import get_settings

Strategy = Literal["long", "short"]
Action = Literal["write", "subscribe", "record"]
Id = Annotated[str, Field(pattern="^[a-zA-Z0-9_-]{1,48}$")]
COOKIE = "zhunban_session"
WORKSPACE = "zhunban_workspace"
BROWSER_LIFETIME = 180 * 24 * 3600
LIFETIME = 12 * 3600


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    user: Id
    account: Id
    sha256: str = Field(pattern="^[0-9a-f]{64}$", repr=False)
    strategies: frozenset[Strategy] = Field(min_length=1)
    actions: frozenset[Action] = frozenset()


@lru_cache
def configured_grants() -> tuple[Grant, ...]:
    try:
        result = TypeAdapter(tuple[Grant, ...]).validate_json(get_settings().strategy_access.get_secret_value())
    except ValueError:
        raise RuntimeError("STRATEGY_ACCESS 格式无效，请检查服务端授权清单") from None
    if len({g.sha256 for g in result}) != len(result) or len({(g.user, g.account) for g in result}) != len(result):
        raise RuntimeError("授权清单的令牌及用户与账户组合必须唯一")
    return result


def public_workspace() -> bool:
    # The default deployment needs no credentials. Explicit token deployments retain their grants.
    return get_settings().allow_public_market and not configured_grants()


# Only run scheduled work for recently active browsers. The opaque cookie restores the same
# records across restarts. There is no shared guest account or client-supplied account ID.
BROWSER_LIMIT = 256
BROWSER_TTL = 24 * 3600
_browsers: TTLCache[str, Grant] = TTLCache(maxsize=BROWSER_LIMIT, ttl=BROWSER_TTL)


def grants() -> tuple[Grant, ...]:
    return tuple(_browsers.values()) if public_workspace() else configured_grants()


def browser_grant(key: str) -> Grant:
    digest = hashlib.sha256(b"zhunban-workspace:" + key.encode("ascii")).hexdigest()
    account = "web_" + digest[:40]
    return Grant(account=account, user=account, sha256=digest,
                 strategies=frozenset({"long", "short"}), actions=frozenset({"write", "record", "subscribe"}))


@dataclass(frozen=True)
class Access:
    grant: Grant | None = None
    session: str | None = None

    @property
    def account(self) -> str:
        return self.grant.account if self.grant else ""

    @property
    def user(self) -> str:
        return self.grant.user if self.grant else ""

    @property
    def active(self) -> bool:
        return self.session is None or _sessions.get(self.session) is self.grant

    def allows(self, strategy: str | None = None, action: str | None = None) -> bool:
        return bool(self.grant and self.active and (not strategy or strategy in self.grant.strategies)
                    and (not action or action in self.grant.actions))

    def describe(self) -> dict:
        return {
            "account": self.account, "user": self.user, "configured": bool(configured_grants()),
            "browser_workspace": public_workspace() and self.grant is not None,
            "public_market": get_settings().allow_public_market,
            "strategies": sorted(self.grant.strategies) if self.grant else [],
            "actions": sorted(self.grant.actions) if self.grant else [],
            "external_push": get_settings().external_push_enabled and not public_workspace(),
        }


_sessions: TTLCache[str, Grant] = TTLCache(maxsize=1024, ttl=LIFETIME)
# Cross-site WebSockets cannot rely on third-party cookies. The opaque handshake
# ticket can be redeemed once by the origin that requested it, never via the URL.
_socket_tickets: TTLCache[str, tuple[str, Access]] = TTLCache(maxsize=1024, ttl=60)
SOCKET_PROTOCOL = "zhunban.v1"
current_access: ContextVar[Access] = ContextVar("current_access", default=Access())


def remember_browser(access: Access) -> None:
    # A health check or an anonymous read of shared data must not start a day of background jobs.
    if public_workspace() and access.grant:
        _browsers[access.account] = access.grant


def identify(conn: HTTPConnection, *, create: bool = False) -> Access:
    if public_workspace():
        key = conn.cookies.get(WORKSPACE) or getattr(conn.state, "workspace", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
            if not create or conn.scope["type"] != "http":
                return Access()
            key = conn.state.workspace = secrets.token_urlsafe(32)
        elif create and conn.scope["type"] == "http" and conn.url.path in {"/api/session", "/api/session/home"}:
            # Reissue the same key at startup to renew its lifetime and upgrade older HTTPS cookies.
            conn.state.workspace = key
        return Access(browser_grant(key))
    key = conn.cookies.get(COOKIE, "")
    return Access(_sessions[key], key) if key in _sessions else Access()


def _secure_cookie(request: Request) -> bool:
    # Vercel and the backend ingress may both terminate TLS. Forwarding hints can only add protection.
    return (get_settings().environment == "production" or request.url.scheme == "https"
            or "https" in {part.strip().lower() for part in request.headers.get("x-forwarded-proto", "").split(",")}
            or any(request.headers.get(h, "").lower().startswith("https://") for h in ("referer", "origin")))


def attach_workspace(request: Request, response: Response) -> None:
    key = getattr(request.state, "workspace", None)
    if key and response.status_code < 400:
        response.set_cookie(WORKSPACE, key, max_age=BROWSER_LIFETIME, httponly=True, samesite="strict",
                            secure=_secure_cookie(request))


def valid_origin(conn: HTTPConnection) -> bool:
    origin = conn.headers.get("origin")
    if not origin:
        return True  # Non-browser clients still need a valid session.
    if origin in get_settings().cors_origin_list:
        return True
    # A Next rewrite changes Host. Accept the original host only for a browser's own
    # same-origin request. Never authorize an arbitrary Origin via a forwarded header alone.
    hosts = {conn.headers.get("host")}
    if conn.headers.get("sec-fetch-site") == "same-origin":
        hosts.add(conn.headers.get("x-forwarded-host"))
    return any(origin == f"{scheme}://{host}" for host in hosts if host for scheme in ("http", "https"))


_PUBLIC = {
    "/api/market/overview", "/api/market/kline", "/api/news", "/api/etfs", "/api/etfs/{symbol}", "/api/etfs/charts/batch",
    "/api/research", "/api/research/lab", "/api/research/ledger", "/api/research/entries", "/ws",
}
_SUBS = {"/api/push/subscriptions", "/api/push/subscriptions/{sub_id}", "/api/push/vapid-public-key",
         "/api/push/test", "/api/alerts/history", "/api/alerts/unread", "/api/alerts/read"}


_ACCOUNT_CHANGES = {
    "/api/etf-watch/{symbol}": "funds", "/api/watchlist": "watchlist",
    "/api/watchlist/{plan_id}": "watchlist", "/api/watchlist/from-candidate": "watchlist",
    "/api/watchlist/sync-auction": "watchlist", "/api/positions": "portfolio",
    "/api/positions/{position_id}/close": "portfolio", "/api/trades": "portfolio",
}


async def authorize(conn: HTTPConnection):
    """Classify the matched route, never a caller-supplied account header or query."""
    path = conn.scope["route"].path
    method = conn.scope.get("method", "GET")
    if path == "/ws" and (protocols := conn.scope.get("subprotocols")):
        if len(protocols) != 2 or protocols[0] != SOCKET_PROTOCOL or not protocols[1].startswith("ticket."):
            raise HTTPException(403, "实时连接参数不符")
        ticket = _socket_tickets.pop(protocols[1][7:], None)
        if not ticket or ticket[0] != conn.headers.get("origin") or not ticket[1].active:
            raise HTTPException(403, "实时连接已过期，请重连")
        access = ticket[1]
        conn.state.socket_protocol = SOCKET_PROTOCOL
    else:
        if (method != "GET" or path == "/ws") and not valid_origin(conn):
            raise HTTPException(403, "请求来源未授权")
        access = identify(conn, create=path not in _PUBLIC and path != "/api/health")
    if path == "/api/health":
        pass
    elif path in _PUBLIC and (get_settings().allow_public_market or access.grant):
        if not get_settings().allow_public_market and path.startswith(("/api/etfs", "/api/research")) and not access.allows("long"):
            raise HTTPException(403, "未授权长期策略")
    elif path in _SUBS:
        if not access.allows(action="subscribe"):
            raise HTTPException(403, "当前用户无权管理提醒")
    elif path == "/api/etf-watch" or path == "/api/etf-watch/{symbol}":
        if not access.allows("long", None if method == "GET" else "write"):
            raise HTTPException(403, "未授权长期自选")
    elif path == "/api/news/sync":
        if not access.allows(action="write"):
            raise HTTPException(403, "未授权同步消息")
    elif path.startswith(("/api/watchlist", "/api/quotes", "/api/portfolio", "/api/positions",
                          "/api/trades", "/api/backtests")):
        action = None
        if method != "GET" and path not in {"/api/backtests/exit", "/api/portfolio/exit-backtest"}:
            action = "record" if path.startswith(("/api/positions", "/api/trades")) else "write"
        if not access.allows("short", action):
            raise HTTPException(403, "当前账户未授予此短线权限")
    else:
        raise HTTPException(403, "未授权")
    token = current_access.set(access)
    try:
        yield
        if path in _ACCOUNT_CHANGES or path in {"/api/etf-watch", "/api/push/subscriptions"} or (
            path in _SUBS and method != "GET"
        ):
            remember_browser(access)
        if method in {"POST", "PUT", "PATCH", "DELETE"} and path in _ACCOUNT_CHANGES:
            from app.services.ws_manager import ws_manager

            await ws_manager.account_changed(access, _ACCOUNT_CHANGES[path])
    finally:
        current_access.reset(token)


auth_router = APIRouter(prefix="/api/session")


class Login(BaseModel):
    token: SecretStr = Field(min_length=24, max_length=512)


@auth_router.get("")
async def session_status(request: Request, response: Response, readonly: bool = False) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    # A read-only export uses a fresh client without a browser workspace.
    return identify(request, create=not readonly).describe()


@auth_router.post("/socket")
async def socket_ticket(request: Request) -> dict[str, str]:
    origin = request.headers.get("origin")
    if not origin or not valid_origin(request):
        raise HTTPException(403, "实时连接来源不符")
    access = identify(request)
    if not access.grant and not get_settings().allow_public_market:
        raise HTTPException(403, "浏览器会话已失效")
    ticket = secrets.token_urlsafe(32)
    _socket_tickets[ticket] = (origin, access)
    return {"ticket": ticket}


@auth_router.post("")
async def login(body: Login, request: Request, response: Response) -> dict:
    if not valid_origin(request):
        raise HTTPException(403, "请求来源未授权")
    digest = hashlib.sha256(body.token.get_secret_value().encode()).hexdigest()
    grant = next((g for g in configured_grants() if hmac.compare_digest(g.sha256, digest)), None)
    if grant is None:
        raise HTTPException(401, "访问令牌无效")
    await revoke(request)
    key = secrets.token_urlsafe(32)
    _sessions[key] = grant
    response.set_cookie(COOKIE, key, max_age=LIFETIME, httponly=True, samesite="strict",
                        secure=_secure_cookie(request))
    response.headers["Cache-Control"] = "private, no-store"
    return Access(grant, key).describe()


async def revoke(request: Request) -> None:
    from app.services.ws_manager import ws_manager

    key = request.cookies.get(COOKIE)
    if key:
        _sessions.pop(key, None)
        await ws_manager.revoke(key)


@auth_router.delete("")
async def logout(request: Request, response: Response) -> dict:
    if not valid_origin(request):
        raise HTTPException(403, "请求来源未授权")
    await revoke(request)
    response.delete_cookie(COOKIE)
    return {"logged_out": True}
