from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PositionTrackingProfile
from app.engine.position_tracking import DEFAULT_EXIT_TRACKING, ExitTrackingParameters


async def get_exit_tracking_parameters(db: AsyncSession) -> ExitTrackingParameters:
    profile = await db.get(PositionTrackingProfile, 1)
    if profile is None:
        return DEFAULT_EXIT_TRACKING
    return ExitTrackingParameters.model_validate_json(profile.parameters_json)


async def save_exit_tracking_parameters(db: AsyncSession, parameters: ExitTrackingParameters) -> None:
    await db.execute(text(
        "INSERT INTO position_tracking_profiles (id, parameters_json) VALUES (1, :parameters) "
        "ON CONFLICT (id) DO UPDATE SET parameters_json = excluded.parameters_json"
    ), {"parameters": parameters.model_dump_json()})
    await db.commit()
