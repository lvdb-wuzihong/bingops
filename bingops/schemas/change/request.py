"""变更单请求/响应 schema 与 ORM 转换函数。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from bingops.models.change.analysis import ChangeAnalysis
from bingops.models.change.event import ChangeEvent
from bingops.models.change.execution import ChangeExecution, ChangeExecutionEvent
from bingops.models.change.gate import ChangeGateDecision
from bingops.models.change.request import (
    ChangeFile,
    ChangeImpactTarget,
    ChangeRequest,
    ChangeTicketLink,
)
from bingops.models.change.verification import VerificationStage
from bingops.schemas.change.analysis import AgentAnalysisResponse
from bingops.schemas.change.approval import ChangeApprovalResponse


def _validate_gray_scale(values: list[int]) -> list[int]:
    if not values:
        return values
    if (
        values[-1] != 100
        or any(v <= 0 or v > 100 for v in values)
        or any(values[i] >= values[i + 1] for i in range(len(values) - 1))
    ):
        raise ValueError("gray_scale must be strictly increasing ints in (0,100] ending with 100")
    return values


class ChangeFileIn(BaseModel):
    """建单提交的文件变更摘要。"""

    file_path: str = Field(min_length=1)
    file_kind: Literal["config", "code", "schema", "other"]
    additions: int = Field(default=0, ge=0)
    deletions: int = Field(default=0, ge=0)


class ChangeCreate(BaseModel):
    """创建变更单请求（轻量提交：应用/新旧版本为主，其余可后补）。"""

    title: str | None = Field(default=None, max_length=256)
    description: str | None = None
    source: Literal["api", "ci"] = "api"
    declared_type: Literal["standard", "normal", "emergency"] = "normal"
    fix_kind: Literal["bugfix", "feature", "other"] = "other"
    emergency_justification: str | None = None
    rollback_cmd: str | None = None
    primary_business_app_id: int | None = None
    previous_code_ref: str = Field(default="", max_length=128)
    code_ref: str = Field(default="", max_length=128)
    external_url: str = Field(default="", max_length=512)
    repo_url: str | None = Field(default=None, max_length=512)
    gray_scale: list[int] = Field(default_factory=list)
    observe_secs: int = Field(default=0, ge=0)
    high_priority: bool = False
    files: list[ChangeFileIn] = Field(default_factory=list)
    business_app_ids: list[int] = Field(default_factory=list)
    resource_ids: list[int] = Field(default_factory=list)

    @field_validator("gray_scale")
    @classmethod
    def _check_gray_scale(cls, value: list[int]) -> list[int]:
        return _validate_gray_scale(value)


class ImpactTargetAdd(BaseModel):
    """手工添加影响对象请求（status=confirmed，source=user）。"""

    target_type: Literal["business_app", "resource"]
    target_id: int


class ImpactTargetPatch(BaseModel):
    """确认/拒绝 suggested 影响对象请求。"""

    status: Literal["confirmed", "rejected"]


class GatePreviewRequest(BaseModel):
    """无状态门禁预检请求。"""

    business_app_ids: list[int] = Field(default_factory=list)
    determined_type: Literal["standard", "normal", "emergency"] = "normal"
    risk_level: Literal["low", "medium", "high"] = "low"
    requires_approval: bool = False
    gray_scale: list[int] | None = None
    observe_secs: int | None = Field(default=None, ge=0)

    @field_validator("gray_scale")
    @classmethod
    def _check_gray_scale(cls, value: list[int] | None) -> list[int] | None:
        return _validate_gray_scale(value) if value is not None else None


class GatePreviewResponse(BaseModel):
    """门禁预检响应。"""

    approved: bool
    target_status: str
    reason: str
    gray_scale: list[int]
    observe_secs: int
    require_approval: bool
    rules_triggered: list[str]
    budget_snapshot: dict


# ── 响应模型 ──────────────────────────────────────────────────────────────────


class ChangeFileResponse(BaseModel):
    id: int
    change_id: int
    file_path: str
    file_kind: str
    additions: int
    deletions: int
    created_at: datetime


class ImpactTargetResponse(BaseModel):
    id: int
    change_id: int
    target_type: str
    target_id: int
    source: str
    status: str
    confidence: str | None = None
    evidence: dict
    confirmed_by: int | None = None
    confirmed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class VerificationStageResponse(BaseModel):
    id: int
    change_id: int
    stage: str
    status: str
    required: bool
    report_url: str | None = None
    summary: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class GateDecisionResponse(BaseModel):
    id: int
    change_id: int
    decision_type: str
    approved: bool
    reason: str | None = None
    gray_scale: list[int]
    observe_secs: int
    require_approval: bool
    budget_snapshot: dict
    rules_triggered: list[str]
    created_at: datetime


class ChangeEventResponse(BaseModel):
    id: int
    change_id: int
    actor_type: str
    actor_id: int | None = None
    action: str
    from_status: str | None = None
    to_status: str | None = None
    payload: dict
    created_at: datetime


class ChangeTicketLinkResponse(BaseModel):
    id: int
    change_id: int
    ticket_id: int
    relation_type: str
    created_at: datetime


class ChangeExecutionEventResponse(BaseModel):
    id: int
    execution_id: int
    status: str
    gray_percent: int | None = None
    summary: str | None = None
    report_url: str | None = None
    payload: dict
    created_at: datetime


class ChangeExecutionResponse(BaseModel):
    id: int
    change_id: int
    provider: str
    rollout_mode: str = "full"
    external_ref: str
    external_url: str | None = None
    status: str
    gray_percent: int | None = None
    summary: str | None = None
    metadata: dict
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    events: list[ChangeExecutionEventResponse] = Field(default_factory=list)


class ChangeResponse(BaseModel):
    id: int
    change_no: str
    title: str
    description: str | None = None
    source: str
    declared_type: str
    determined_type: str
    fix_kind: str
    emergency_justification: str | None = None
    risk_level: str
    creator_id: int
    rollback_cmd: str | None = None
    primary_business_app_id: int | None = None
    previous_code_ref: str = ""
    code_ref: str
    external_url: str
    repo_url: str | None = None
    gray_scale: list[int]
    observe_secs: int
    high_priority: bool
    status: str
    status_reason: str | None = None
    requires_approval: bool
    grading_snapshot: dict
    approved_at: datetime | None = None
    frozen_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ChangeDetailResponse(ChangeResponse):
    files: list[ChangeFileResponse] = Field(default_factory=list)
    impact_targets: list[ImpactTargetResponse] = Field(default_factory=list)
    verification_stages: list[VerificationStageResponse] = Field(default_factory=list)
    latest_gate_decision: GateDecisionResponse | None = None
    approvals: list[ChangeApprovalResponse] = Field(default_factory=list)
    events: list[ChangeEventResponse] = Field(default_factory=list)
    ticket_links: list[ChangeTicketLinkResponse] = Field(default_factory=list)
    executions: list[ChangeExecutionResponse] = Field(default_factory=list)
    analyses: list[AgentAnalysisResponse] = Field(default_factory=list)


def change_to_response(change: ChangeRequest) -> dict:
    """ORM 变更单转响应字典。"""
    return ChangeResponse(
        id=change.id,
        change_no=change.change_no,
        title=change.title,
        description=change.description,
        source=change.source,
        declared_type=change.declared_type,
        determined_type=change.determined_type,
        fix_kind=change.fix_kind,
        emergency_justification=change.emergency_justification,
        risk_level=change.risk_level,
        creator_id=change.creator_id,
        rollback_cmd=change.rollback_cmd,
        primary_business_app_id=change.primary_business_app_id,
        previous_code_ref=change.previous_code_ref,
        code_ref=change.code_ref,
        external_url=change.external_url,
        repo_url=change.repo_url,
        gray_scale=change.gray_scale or [],
        observe_secs=change.observe_secs,
        high_priority=change.high_priority,
        status=change.status,
        status_reason=change.status_reason,
        requires_approval=change.requires_approval,
        grading_snapshot=change.grading_snapshot or {},
        approved_at=change.approved_at,
        frozen_at=change.frozen_at,
        created_at=change.created_at,
        updated_at=change.updated_at,
    ).model_dump(mode="json")


def file_to_response(file: ChangeFile) -> dict:
    return ChangeFileResponse(
        id=file.id,
        change_id=file.change_id,
        file_path=file.file_path,
        file_kind=file.file_kind,
        additions=file.additions,
        deletions=file.deletions,
        created_at=file.created_at,
    ).model_dump(mode="json")


def impact_target_to_response(target: ChangeImpactTarget) -> dict:
    return ImpactTargetResponse(
        id=target.id,
        change_id=target.change_id,
        target_type=target.target_type,
        target_id=target.target_id,
        source=target.source,
        status=target.status,
        confidence=target.confidence,
        evidence=target.evidence or {},
        confirmed_by=target.confirmed_by,
        confirmed_at=target.confirmed_at,
        created_at=target.created_at,
        updated_at=target.updated_at,
    ).model_dump(mode="json")


def verification_stage_to_response(stage: VerificationStage) -> dict:
    return VerificationStageResponse(
        id=stage.id,
        change_id=stage.change_id,
        stage=stage.stage,
        status=stage.status,
        required=stage.required,
        report_url=stage.report_url,
        summary=stage.summary,
        started_at=stage.started_at,
        finished_at=stage.finished_at,
    ).model_dump(mode="json")


def gate_decision_to_response(decision: ChangeGateDecision) -> dict:
    return GateDecisionResponse(
        id=decision.id,
        change_id=decision.change_id,
        decision_type=decision.decision_type,
        approved=decision.approved,
        reason=decision.reason,
        gray_scale=decision.gray_scale or [],
        observe_secs=decision.observe_secs,
        require_approval=decision.require_approval,
        budget_snapshot=decision.budget_snapshot or {},
        rules_triggered=decision.rules_triggered or [],
        created_at=decision.created_at,
    ).model_dump(mode="json")


def event_to_response(event: ChangeEvent) -> dict:
    return ChangeEventResponse(
        id=event.id,
        change_id=event.change_id,
        actor_type=event.actor_type,
        actor_id=event.actor_id,
        action=event.action,
        from_status=event.from_status,
        to_status=event.to_status,
        payload=event.payload or {},
        created_at=event.created_at,
    ).model_dump(mode="json")


def ticket_link_to_response(link: ChangeTicketLink) -> dict:
    return ChangeTicketLinkResponse(
        id=link.id,
        change_id=link.change_id,
        ticket_id=link.ticket_id,
        relation_type=link.relation_type,
        created_at=link.created_at,
    ).model_dump(mode="json")


def execution_event_to_response(event: ChangeExecutionEvent) -> dict:
    return ChangeExecutionEventResponse(
        id=event.id,
        execution_id=event.execution_id,
        status=event.status,
        gray_percent=event.gray_percent,
        summary=event.summary,
        report_url=event.report_url,
        payload=event.payload or {},
        created_at=event.created_at,
    ).model_dump(mode="json")


def execution_to_response(
    execution: ChangeExecution, events: list[ChangeExecutionEvent] | None = None,
) -> dict:
    return ChangeExecutionResponse(
        id=execution.id,
        change_id=execution.change_id,
        provider=execution.provider,
        rollout_mode=execution.rollout_mode,
        external_ref=execution.external_ref,
        external_url=execution.external_url,
        status=execution.status,
        gray_percent=execution.gray_percent,
        summary=execution.summary,
        metadata=execution.metadata_json or {},
        started_at=execution.started_at,
        finished_at=execution.finished_at,
        created_at=execution.created_at,
        updated_at=execution.updated_at,
        events=[execution_event_to_response(e) for e in (events or [])],
    ).model_dump(mode="json")


def analysis_to_response(analysis: ChangeAnalysis) -> dict:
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

