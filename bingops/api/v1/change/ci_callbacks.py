"""CI 验证回调 API（机器对机器，X-CI-Token，fail-closed）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.api.dependencies import get_db_session
from bingops.core.config import settings
from bingops.core.exceptions import AuthenticationError
from bingops.core.response import success_response
from bingops.schemas.change.request import execution_to_response
from bingops.schemas.change.verification import (
    CiDiffReportRequest,
    CiStageCallback,
    ExecutionEventReport,
    ExecutionRegisterRequest,
)
from bingops.services.change import diff_service, execution_service, verification_service

router = APIRouter(prefix="/api/v1/ci", tags=["ci"])


def _verify_ci_token(x_ci_token: str | None) -> None:
    """校验 X-CI-Token；未配置时拒绝全部回调（fail-closed）。"""
    if not settings.change_ci_callback_token:
        raise AuthenticationError(
            "CI callback token not configured (BINGOPS_CHANGE_CI_CALLBACK_TOKEN)"
        )
    if x_ci_token != settings.change_ci_callback_token:
        raise AuthenticationError("Invalid CI callback token")


@router.post("/changes/{change_id}/files")
async def report_change_files(
    change_id: int,
    payload: CiDiffReportRequest,
    x_ci_token: str | None = Header(default=None, alias="X-CI-Token"),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """CI（Jenkins）上报 git diff 文件明细，自动写入 change_files。"""
    _verify_ci_token(x_ci_token)
    data = await diff_service.store_reported_diff(session, change_id, payload)
    return success_response(data=data, message="synced")


@router.post("/changes/{change_id}/stages/{stage}")
async def callback_change_stage(
    change_id: int,
    stage: str,
    payload: CiStageCallback,
    x_ci_token: str | None = Header(default=None, alias="X-CI-Token"),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """CI 上报验证阶段结果（幂等；全必需阶段通过后自动触发门禁评估）。"""
    _verify_ci_token(x_ci_token)
    change = await verification_service.handle_ci_stage(session, change_id, stage, payload)
    return success_response(data={
        "change_id": change.id,
        "change_no": change.change_no,
        "stage": stage,
        "stage_status": payload.status,
        "change_status": change.status,
        "status_reason": change.status_reason,
    })


@router.post("/changes/{change_id}/executions")
async def register_change_execution(
    change_id: int,
    payload: ExecutionRegisterRequest,
    x_ci_token: str | None = Header(default=None, alias="X-CI-Token"),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """外部 CI/CD 登记发布执行（门禁放行 approved → graying；幂等）。"""
    _verify_ci_token(x_ci_token)
    execution, change = await execution_service.register_execution(
        session, change_id, payload,
    )
    data = execution_to_response(execution)
    data["change_status"] = change.status
    return success_response(data=data, message="registered", http_status=201)


@router.post("/changes/{change_id}/executions/{execution_id}/events")
async def report_change_execution_event(
    change_id: int,
    execution_id: int,
    payload: ExecutionEventReport,
    x_ci_token: str | None = Header(default=None, alias="X-CI-Token"),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """外部 CI/CD 上报灰度/观察/终态（终态不可改写；同终态重报幂等）。"""
    _verify_ci_token(x_ci_token)
    execution, change = await execution_service.report_execution_event(
        session, change_id, execution_id, payload,
    )
    data = execution_to_response(execution)
    data["change_status"] = change.status
    return success_response(data=data, message="reported")
