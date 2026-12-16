"""Two fixed projections. No workspace, log files, query options or upstream calls."""
import hashlib
import hmac
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.access import configured_grants
from app.config import get_settings
from app.db.auction_audit import summary

router = APIRouter(prefix="/api")


def _operator(request: Request) -> bool:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        return False
    match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43,128})", headers[0], re.ASCII | re.IGNORECASE)
    expected = get_settings().auction_audit_token_sha256.get_secret_value()
    if not match or not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    actual = hashlib.sha256(match[1].encode("ascii")).hexdigest()
    return hmac.compare_digest(actual, expected) and not any(
        hmac.compare_digest(g.sha256, actual) for g in configured_grants()
    )


async def _read(request: Request, *, operator: bool) -> JSONResponse:
    headers = {"Vary": "Authorization", "Cache-Control": "private, no-store"}
    if operator and not _operator(request):
        return JSONResponse({"detail": "Forbidden"}, status_code=403, headers=headers)
    if request.scope["query_string"]:
        return JSONResponse({"detail": "No query parameters"}, status_code=400, headers=headers)
    try:
        return JSONResponse(await summary(operator=operator), headers=headers)
    except Exception:
        return JSONResponse({"detail": "Unavailable"}, status_code=503, headers=headers)


@router.get("/health/auction")
async def auction_heartbeat(request: Request):
    return await _read(request, operator=False)


@router.get("/ops/auction")
async def auction_summary(request: Request):
    return await _read(request, operator=True)
