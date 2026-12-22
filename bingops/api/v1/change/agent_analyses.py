"""AI 分析回写 API（机器对机器，X-Agent-Token，fail-closed）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.api.dependencies import get_db_session
from bingops.core.config import settings
from bingops.core.exceptions import AuthenticationError
from bingops.core.response import success_response
from bingops.schemas.change.analysis import AgentAnalysisCreate, analysis_to_response
from bingops.services.change import analysis_service

router = APIRouter(prefix="/api/v1/integrations/agent", tags=["integrations-agent"])


def _verify_agent_token(agent_token: str | None) -> None:
    """校验 X-Agent-Token；未配置时拒绝全部回写（fail-closed）。"""
    if not settings.change_agent_token:
        raise AuthenticationError(
            "Change agent token not configured (BINGOPS_CHANGE_AGENT_TOKEN)"
        )
    if agent_token != settings.change_agent_token:
        raise AuthenticationError("Invalid agent token")


@router.post("/changes/{change_id}/analyses")
async def submit_agent_analysis(
    change_id: int,
    payload: AgentAnalysisCreate,
    x_agent_token: str | None = Header(default=None, alias="X-Agent-Token"),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """写入 AI 分析记录、候选影响对象（source=ai_agent/status=suggested）与事件。

    不能修改状态、影响对象确认状态、审批、门禁或执行记录。
    """
    _verify_agent_token(x_agent_token)
    analysis = await analysis_service.submit_agent_analysis(session, change_id, payload)
    return success_response(
        data=analysis_to_response(analysis), message="accepted", http_status=201,
    )
