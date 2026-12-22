"""变更审批任务 API 路由（/api/v1/change-approvals）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.api.dependencies import get_current_user, get_db_session, require_permission
from bingops.core.response import paginated_response, success_response
from bingops.models.user import User
from bingops.schemas.change.approval import (
    ApprovalDecisionRequest,
    approval_to_response,
)
from bingops.services.change import approval_service

router = APIRouter(prefix="/api/v1/change-approvals", tags=["change-approvals"])


@router.get("")
async def list_approvals(
    status: str | None = Query(default=None, description="pending|approved|rejected|cancelled"),
    approval_type: str | None = Query(default=None),
    change_id: int | None = Query(default=None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:list"),
) -> dict:
    """审批任务列表（待审列表按用户权限过滤，或签）。"""
    items, total = await approval_service.list_approvals(
        session,
        user,
        status=status,
        approval_type=approval_type,
        change_id=change_id,
        page=page,
        page_size=page_size,
    )
    return paginated_response(items=items, total=total, page=page, page_size=page_size)


@router.post("/{approval_id}/approve")
async def approve_task(
    approval_id: int,
    payload: ApprovalDecisionRequest,
    session: AsyncSession = Depends(get_db_session),
    user: User = Depends(get_current_user),
) -> dict:
    """同意审批（权限由任务 required_permission 校验，禁止自批）。"""
    approval, change = await approval_service.decide_approval(
        session, approval_id, "approve", user, payload.comment,
    )
    return success_response(
        data=approval_to_response(approval, change), message="approved",
    )


@router.post("/{approval_id}/reject")
async def reject_task(
    approval_id: int,
    payload: ApprovalDecisionRequest,
    session: AsyncSession = Depends(get_db_session),
    user: User = Depends(get_current_user),
) -> dict:
    """拒绝审批（权限由任务 required_permission 校验，禁止自批）。"""
    approval, change = await approval_service.decide_approval(
        session, approval_id, "reject", user, payload.comment,
    )
    return success_response(
        data=approval_to_response(approval, change), message="rejected",
    )
