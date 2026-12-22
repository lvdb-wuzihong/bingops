"""SLO 配置管理与当前预算状态查询（docs/change-management-design.md §12.5）。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.config import settings
from bingops.core.exceptions import ConflictError, ExternalServiceError, NotFoundError
from bingops.models.change.gate import SloConfig
from bingops.models.cmdb.business_app import CmdbBusinessApp
from bingops.repositories.change.approval_repo import SloConfigRepo
from bingops.schemas.change.slo import SloConfigCreate, SloConfigUpdate
from bingops.services.change import gate_service

logger = logging.getLogger(f"bingops.{__name__}")


async def _get_app_or_fail(session: AsyncSession, business_app_id: int) -> CmdbBusinessApp:
    app = await session.get(CmdbBusinessApp, business_app_id)
    if app is None:
        raise NotFoundError("CmdbBusinessApp", str(business_app_id))
    return app


async def list_slos(
    session: AsyncSession, business_app_id: int | None = None,
) -> list[tuple[SloConfig, CmdbBusinessApp]]:
    return await SloConfigRepo(session).list_enabled_with_app(business_app_id)


async def create_slo(
    session: AsyncSession, payload: SloConfigCreate,
) -> tuple[SloConfig, CmdbBusinessApp]:
    app = await _get_app_or_fail(session, payload.business_app_id)
    repo = SloConfigRepo(session)
    if payload.enabled and await repo.get_enabled_by_app(payload.business_app_id) is not None:
        raise ConflictError(
            "SloConfig", f"business app {payload.business_app_id} already has an enabled SLO"
        )
    config = SloConfig(
        business_app_id=payload.business_app_id,
        target=payload.target,
        window_type=payload.window_type,
        measurement=payload.measurement,
        query_config=payload.query_config,
        enabled=payload.enabled,
    )
    try:
        config = await repo.create(config)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError(
            "SloConfig", f"business app {payload.business_app_id} already has an enabled SLO"
        ) from exc
    logger.info(
        "SLO config created",
        extra={"slo_id": config.id, "business_app_id": config.business_app_id},
    )
    return config, app


async def update_slo(
    session: AsyncSession, slo_id: int, payload: SloConfigUpdate,
) -> tuple[SloConfig, CmdbBusinessApp]:
    repo = SloConfigRepo(session)
    config = await repo.get_by_id(slo_id)
    if config is None:
        raise NotFoundError("SloConfig", str(slo_id))
    data = payload.model_dump(exclude_unset=True)
    if data.get("enabled") is True and not config.enabled:
        other = await repo.get_enabled_by_app(config.business_app_id)
        if other is not None and other.id != config.id:
            raise ConflictError(
                "SloConfig",
                f"business app {config.business_app_id} already has an enabled SLO",
            )
    for key, value in data.items():
        setattr(config, key, value)
    try:
        config = await repo.update(config)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError(
            "SloConfig", f"business app {config.business_app_id} already has an enabled SLO"
        ) from exc
    app = await _get_app_or_fail(session, config.business_app_id)
    logger.info("SLO config updated", extra={"slo_id": slo_id})
    return config, app


async def delete_slo(session: AsyncSession, slo_id: int) -> None:
    repo = SloConfigRepo(session)
    config = await repo.get_by_id(slo_id)
    if config is None:
        raise NotFoundError("SloConfig", str(slo_id))
    await repo.delete(config)
    await session.commit()
    logger.info("SLO config deleted", extra={"slo_id": slo_id})


async def list_budgets(
    session: AsyncSession,
    *,
    business_app_id: int | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """按业务应用返回当前错误预算状态（含 no_slo 标记）。"""
    moment = now or datetime.now(UTC)
    pairs = await SloConfigRepo(session).list_enabled_with_app(business_app_id)
    apps_by_id: dict[int, CmdbBusinessApp] = {app.id: app for _cfg, app in pairs}
    app_config_present: set[int] = {cfg.business_app_id for cfg, _app in pairs}

    if business_app_id is not None and business_app_id not in app_config_present:
        app = await session.get(CmdbBusinessApp, business_app_id)
        if app is None:
            raise NotFoundError("CmdbBusinessApp", str(business_app_id))
        apps_by_id[app.id] = app

    app_ids = sorted(apps_by_id)
    if not app_ids:
        return []
    try:
        results = await gate_service.load_budgets(session, app_ids, moment)
    except Exception as exc:
        logger.exception("Failed to load budgets", extra={"app_ids": app_ids})
        raise ExternalServiceError("budget_provider", str(exc)) from exc

    by_app = {result.business_app_id: result for result in results}
    items: list[dict] = []
    for app_id in app_ids:
        app = apps_by_id[app_id]
        result = by_app[app_id]
        if not result.has_slo:
            status = "no_slo"
        elif result.remaining_ratio < settings.change_freeze_threshold:
            status = "exhausted"
        elif result.remaining_ratio < settings.change_conservative_threshold:
            status = "conservative"
        else:
            status = "sufficient"
        items.append({
            "business_app_id": app_id,
            "business_app_name": app.name,
            "app_code": app.app_code,
            "has_slo": result.has_slo,
            "status": status,
            "target": result.target,
            "window_type": result.window_type,
            "window_minutes": result.window_minutes,
            "allowed_downtime_minutes": round(result.allowed_downtime_minutes, 2),
            "consumed_downtime_minutes": round(result.consumed_downtime_minutes, 2),
            "remaining_ratio": round(result.remaining_ratio, 6),
            "remaining_percent": round(result.remaining_ratio * 100, 2),
            "last_incident_at": (
                result.last_incident_at.isoformat()
                if result.last_incident_at is not None else None
            ),
            "consecutive_failed_changes": result.consecutive_failed_changes,
        })
    return items
