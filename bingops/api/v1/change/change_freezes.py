"""变更封禁窗口 API 路由（/api/v1/change-freezes，canonical 路径）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.api.dependencies import get_db_session, require_permission
from bingops.core.response import success_response
from bingops.models.ticket import ChangeFreeze
from bingops.models.user import User
from bingops.schemas.change.freeze import FreezeCreate, FreezeResponse
from bingops.services.change import freeze_service

router = APIRouter(prefix="/api/v1/change-freezes", tags=["change-freezes"])


def _freeze_to_response(freeze: ChangeFreeze) -> dict:
    return FreezeResponse(
        id=freeze.id,
        name=freeze.name,
        reason=freeze.reason,
        scope=freeze.scope,
        starts_at=freeze.starts_at,
        ends_at=freeze.ends_at,
        created_by=freeze.created_by,
        created_at=freeze.created_at,
        updated_at=freeze.updated_at,
    ).model_dump(mode="json")


@router.get("")
async def list_freezes(
    active_only: bool = Query(default=False),
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change_freeze:list"),
) -> dict:
    """变更封禁窗口列表。"""
    freezes = await freeze_service.list_freezes(session, active_only=active_only)
    return success_response(data=[_freeze_to_response(f) for f in freezes])


@router.post("")
async def create_freeze(
    payload: FreezeCreate,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change_freeze:create"),
) -> dict:
    """创建变更封禁窗口（全局或模型范围）。"""
    freeze = await freeze_service.create_freeze(session, payload, user)
    return success_response(
        data=_freeze_to_response(freeze), message="created", http_status=201,
    )


@router.delete("/{freeze_id}")
async def delete_freeze(
    freeze_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change_freeze:delete"),
) -> dict:
    """删除变更封禁窗口。"""
    await freeze_service.delete_freeze(session, freeze_id, user)
    return success_response(message="deleted")
