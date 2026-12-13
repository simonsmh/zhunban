from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PositionTrackingProfile
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING, ExitTrackingParameters


async def get_exit_tracking_parameters(db: AsyncSession) -> ExitTrackingParameters:
    access = db.info.get("access")
    profile = await db.get(PositionTrackingProfile, access.account) if access and access.allows("short") else None
    if profile is None:
        return DEFAULT_EXIT_TRACKING
    return ExitTrackingParameters.model_validate_json(profile.parameters_json)


async def save_exit_tracking_parameters(db: AsyncSession, parameters: ExitTrackingParameters) -> None:
    access = db.info["access"]
    if not access.allows("short", "write"):
        raise PermissionError("无权修改离场参数")
    await db.merge(PositionTrackingProfile(account_id=access.account, parameters_json=parameters.model_dump_json()))
    await db.commit()
