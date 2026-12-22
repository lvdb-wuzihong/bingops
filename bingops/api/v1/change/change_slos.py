"""变更 SLO 配置 API 路由（/api/v1/change-slos）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.api.dependencies import get_db_session, require_permission
from bingops.core.response import success_response
from bingops.models.user import User
from bingops.schemas.change.slo import (
    SloConfigCreate,
    SloConfigUpdate,
    slo_to_response,
)
from bingops.services.change import slo_service

router = APIRouter(prefix="/api/v1/change-slos", tags=["change-slos"])


@router.get("")
async def list_slos(
    business_app_id: int | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change_slo:list"),
) -> dict:
    """SLO 配置列表（可按 business_app_id 过滤）。"""
    pairs = await slo_service.list_slos(session, business_app_id)
    return success_response(data=[
        slo_to_response(config, app.name, app.app_code) for config, app in pairs
    ])


@router.post("")
async def create_slo(
    payload: SloConfigCreate,
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change_slo:create"),
) -> dict:
    """新建/启用 SLO 配置（同一应用仅一个 enabled）。"""
    config, app = await slo_service.create_slo(session, payload)
    return success_response(
        data=slo_to_response(config, app.name, app.app_code),
        message="created",
        http_status=201,
    )


@router.put("/{slo_id}")
async def update_slo(
    slo_id: int,
    payload: SloConfigUpdate,
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change_slo:update"),
) -> dict:
    """修改 SLO 目标/窗口/查询配置/启停。"""
    config, app = await slo_service.update_slo(session, slo_id, payload)
    return success_response(data=slo_to_response(config, app.name, app.app_code))


@router.delete("/{slo_id}")
async def delete_slo(
    slo_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change_slo:delete"),
) -> dict:
    """删除/停用 SLO 配置。"""
    await slo_service.delete_slo(session, slo_id)
    return success_response(message="deleted")
