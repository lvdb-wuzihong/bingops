"""AI 分析回写 schema（机器对机器，X-Agent-Token）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from bingops.models.change.analysis import ChangeAnalysis


class ImpactCandidate(BaseModel):
    """AI 建议的影响对象候选（只能以 suggested 写入，人工确认前不参与门禁）。"""

    target_type: Literal["business_app", "resource"]
    target_id: int
    confidence: Literal["high", "medium", "low"] | None = None
    evidence: dict = Field(default_factory=dict)


class NewDependencySuggestion(BaseModel):
    """AI 建议的新增应用依赖（仅建议，不直接写 CMDB）。"""

    from_app: str = Field(min_length=1, max_length=128)
    to_app: str = Field(min_length=1, max_length=128)
    kind: str = Field(default="unknown", max_length=32, description="http/rpc/mq/db/unknown")
    evidence: dict = Field(default_factory=dict)
    confidence: Literal["high", "medium", "low"] | None = None


class AgentAnalysisCreate(BaseModel):
    """外部 Agent 回写分析结果请求。"""

    analysis_type: Literal["impact_suggestion", "risk_precheck", "retro_related"]
    result: dict = Field(
        default_factory=dict, description="结构化分析结果（JSON Schema 由 Agent 侧约束）",
    )
    model_name: str | None = Field(default=None, max_length=128)
    prompt_version: str | None = Field(default=None, max_length=128)
    impact_candidates: list[ImpactCandidate] = Field(
        default_factory=list,
        description="候选影响对象；也可放在 result.impact_candidates 中",
    )
    new_dependencies: list[NewDependencySuggestion] = Field(
        default_factory=list,
        description="新增依赖建议；写入 result.new_dependencies（不直接写 CMDB）",
    )


class AgentAnalysisResponse(BaseModel):
    """AI 分析记录响应。"""

    id: int
    change_id: int
    analysis_type: str
    status: str
    result: dict
    model_name: str | None = None
    prompt_version: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


def analysis_to_response(analysis: ChangeAnalysis) -> dict:
    """ORM 分析记录转响应字典。"""
    return AgentAnalysisResponse(
        id=analysis.id,
        change_id=analysis.change_id,
        analysis_type=analysis.analysis_type,
        status=analysis.status,
        result=analysis.result or {},
        model_name=analysis.model_name,
        prompt_version=analysis.prompt_version,
        error_message=analysis.error_message,
        created_at=analysis.created_at,
        updated_at=analysis.updated_at,
    ).model_dump(mode="json")
