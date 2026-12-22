"""变更单 API 路由（/api/v1/changes）。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.api.dependencies import get_db_session, require_permission
from bingops.core.response import paginated_response, success_response
from bingops.models.user import User
from bingops.schemas.change.approval import approval_to_response
from bingops.schemas.change.request import (
    ChangeCreate,
    GatePreviewRequest,
    ImpactTargetAdd,
    ImpactTargetPatch,
    impact_target_to_response,
)
from bingops.services.change import (
    app_version_service,
    approval_service,
    diff_service,
    request_service,
    slo_service,
)

router = APIRouter(prefix="/api/v1/changes", tags=["change"])


@router.post("")
async def create_change(
    payload: ChangeCreate,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:create"),
) -> dict:
    """创建变更单：自动分级 + 初始化验证阶段（进入 verifying）。"""
    change = await request_service.create_change(session, payload, user)
    detail = await request_service.get_change_detail(session, change.id)
    return success_response(data=detail, message="Change created", http_status=201)


@router.get("/budgets")
async def list_change_budgets(
    business_app_id: int | None = Query(default=None, description="按业务应用过滤"),
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change:list"),
) -> dict:
    """按业务应用查询当前错误预算状态（剩余比例/已消耗/最近故障/连续失败）。"""
    items = await slo_service.list_budgets(session, business_app_id=business_app_id)
    return success_response(data=items)


@router.get("/app-current-version")
async def get_app_current_version(
    business_app_id: int = Query(..., description="业务应用 ID"),
    env: str | None = Query(
        default=None,
        description="环境（如 prod），按资源 env/k8s:env 标签过滤",
    ),
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change:create"),
) -> dict:
    """读取业务应用当前部署版本（CMDB k8s_workload 镜像 tag 解析）。"""
    data = await app_version_service.get_app_current_version(
        session, business_app_id, env,
    )
    return success_response(data=data)


@router.post("/gate/preview")
async def preview_gate(
    payload: GatePreviewRequest,
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change:create"),
) -> dict:
    """无状态门禁预检（不落库，供 CI gate 查询）。"""
    data = await request_service.gate_preview(session, payload)
    return success_response(data=data)


@router.get("")
async def list_changes(
    status: str | None = None,
    determined_type: str | None = None,
    risk_level: str | None = None,
    business_app_id: int | None = None,
    creator_id: int | None = None,
    keyword: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change:list"),
) -> dict:
    """变更单分页列表。"""
    items, total = await request_service.list_changes(
        session,
        status=status,
        determined_type=determined_type,
        risk_level=risk_level,
        business_app_id=business_app_id,
        creator_id=creator_id,
        keyword=keyword,
        created_from=created_from,
        created_to=created_to,
        page=page,
        page_size=page_size,
    )
    return paginated_response(items=items, total=total, page=page, page_size=page_size)


@router.get("/{change_id}")
async def get_change(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: User = require_permission("change:list"),
) -> dict:
    """变更单详情（基础信息/文件/影响对象/阶段/门禁/审批/事件/关联/分析）。"""
    data = await request_service.get_change_detail(session, change_id)
    return success_response(data=data)


@router.post("/{change_id}/cancel")
async def cancel_change(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:cancel"),
) -> dict:
    """取消变更（允许状态见状态机；创建人或管理权限）。"""
    data = await request_service.cancel_change(session, change_id, user)
    return success_response(data=data, message="Change cancelled")


@router.post("/{change_id}/confirm")
async def confirm_change(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:update"),
) -> dict:
    """确认影响范围/文件变更：重新分级并进入验证或门禁。"""
    data = await request_service.confirm_change(session, change_id, user)
    return success_response(data=data, message="confirmed")


@router.post("/{change_id}/diff/sync")
async def sync_change_diff(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:update"),
) -> dict:
    """同步文件变更明细（Git Diff 服务拉取，或读取 CI 已上报结果）。"""
    data = await diff_service.sync_diff_for_change(session, change_id, user.id)
    return success_response(data=data, message="synced")


@router.post("/{change_id}/recheck")
async def recheck_change(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:operate"),
) -> dict:
    """重新执行门禁裁决（pending_gate/frozen/queued 场景）。"""
    data = await request_service.recheck_change(session, change_id, user)
    return success_response(data=data, message="Gate rechecked")


@router.post("/{change_id}/impact-targets")
async def add_impact_target(
    change_id: int,
    payload: ImpactTargetAdd,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:update"),
) -> dict:
    """手工添加影响对象（status=confirmed，source=user）。"""
    target = await request_service.add_impact_target(session, change_id, payload, user)
    return success_response(data=impact_target_to_response(target), message="created")


@router.patch("/{change_id}/impact-targets/{target_id}")
async def patch_impact_target(
    change_id: int,
    target_id: int,
    payload: ImpactTargetPatch,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:update"),
) -> dict:
    """确认/拒绝 suggested 影响对象。"""
    target = await request_service.patch_impact_target(
        session, change_id, target_id, payload, user,
    )
    return success_response(data=impact_target_to_response(target))


@router.post("/{change_id}/impact-resolve")
async def resolve_impacts(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:update"),
) -> dict:
    """重新运行确定性 impact_resolver。"""
    targets = await request_service.resolve_impacts(session, change_id, user)
    return success_response(
        data=[impact_target_to_response(t) for t in targets],
        message="resolved",
    )


@router.post("/{change_id}/unfreeze-requests")
async def create_unfreeze_request(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:update"),
) -> dict:
    """冻结变更申请解冻特批（frozen → pending_approval）。"""
    approval = await approval_service.create_unfreeze_request(session, change_id, user)
    return success_response(data=approval_to_response(approval), message="requested")


@router.post("/{change_id}/priority-jump-requests")
async def create_priority_jump_request(
    change_id: int,
    session: AsyncSession = Depends(get_db_session),
    user: User = require_permission("change:update"),
) -> dict:
    """queued 且 high_priority 申请插队（queued → pending_approval）。"""
    approval = await approval_service.create_priority_jump_request(session, change_id, user)
    return success_response(data=approval_to_response(approval), message="requested")
