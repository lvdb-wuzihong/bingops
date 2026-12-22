"""CI 验证流水线与阶段回调编排（docs/change-management-design.md §10）。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.exceptions import NotFoundError, ValidationError
from bingops.models.change.request import ChangeRequest
from bingops.models.change.verification import VerificationStage
from bingops.repositories.change.request_repo import ChangeEventRepo, ChangeRequestRepo
from bingops.repositories.change.verification_repo import VerificationStageRepo
from bingops.schemas.change.verification import CiStageCallback
from bingops.services.change import gate_service, state
from bingops.services.change.providers.notifier import notify_change_creator

logger = logging.getLogger(f"bingops.{__name__}")

STAGES: tuple[str, ...] = (
    "static_analysis",
    "unit_test",
    "integration_test",
    "security_scan",
)
_ALL_REQUIRED = frozenset(STAGES)
_EMERGENCY_REQUIRED = frozenset({"static_analysis", "unit_test", "security_scan"})

_STAGE_TERMINAL = ("passed", "failed", "skipped")
_STAGE_ALLOWED = {
    "pending": ("running", "passed", "failed", "skipped"),
    "running": ("passed", "failed", "skipped"),
}


def required_stages_for(determined_type: str) -> frozenset[str]:
    """按系统判定级别返回必需阶段集合。"""
    if determined_type == "emergency":
        return _EMERGENCY_REQUIRED
    return _ALL_REQUIRED


async def initialize_stages(
    session: AsyncSession, change: ChangeRequest,
) -> list[VerificationStage]:
    """建单后初始化验证阶段（必需 pending，非必需 skipped + required=false）。"""
    required = required_stages_for(change.determined_type)
    repo = VerificationStageRepo(session)
    stages: list[VerificationStage] = []
    for stage_name in STAGES:
        is_required = stage_name in required
        stages.append(await repo.create(VerificationStage(
            change_id=change.id,
            stage=stage_name,
            status="pending" if is_required else "skipped",
            required=is_required,
        )))
    return stages



async def handle_ci_stage(
    session: AsyncSession,
    change_id: int,
    stage: str,
    payload: CiStageCallback,
) -> ChangeRequest:
    """处理 CI 阶段回调：幂等、终态防改写、阶段通过触发门禁评估。"""
    if stage not in STAGES:
        raise ValidationError(f"unknown verification stage: {stage}")

    change_repo = ChangeRequestRepo(session)
    change = await change_repo.get_for_update(change_id)
    if change is None:
        raise NotFoundError("ChangeRequest", str(change_id))

    stage_repo = VerificationStageRepo(session)
    stage_row = await stage_repo.get_by_change_stage(change_id, stage)
    if stage_row is None:
        raise NotFoundError("VerificationStage", f"{change_id}/{stage}")

    # 幂等：重复提交相同终态直接返回；改写终态拒绝
    if stage_row.status in _STAGE_TERMINAL:
        if payload.status == stage_row.status:
            return change
        raise ValidationError(
            f"stage '{stage}' is already terminal ({stage_row.status}); cannot overwrite"
        )
    if payload.status == "skipped" and stage_row.required:
        raise ValidationError(f"required stage '{stage}' cannot be skipped")
    allowed = _STAGE_ALLOWED.get(stage_row.status, ())
    if payload.status not in allowed:
        raise ValidationError(
            f"invalid stage transition: {stage_row.status} -> {payload.status}"
        )
    if stage_row.status == payload.status:
        return change
    if change.status != "verifying":
        raise ValidationError(
            f"change is not verifying (status={change.status}); stage callback rejected"
        )

    now = datetime.now(UTC)
    stage_row.status = payload.status
    if payload.report_url is not None:
        stage_row.report_url = payload.report_url
    if payload.summary is not None:
        stage_row.summary = payload.summary
    if payload.started_at is not None:
        stage_row.started_at = payload.started_at
    elif stage_row.started_at is None and payload.status in ("running", *_STAGE_TERMINAL):
        stage_row.started_at = now
    if payload.status in _STAGE_TERMINAL:
        stage_row.finished_at = payload.finished_at or now
    await stage_repo.update(stage_row)

    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change_id,
        actor_type="ci",
        action="stage_updated",
        payload={
            "stage": stage,
            "status": stage_row.status,
            "report_url": stage_row.report_url,
            "summary": stage_row.summary,
        },
    )

    stages = await stage_repo.list_by_change(change_id)
    failed_required = any(s.required and s.status == "failed" for s in stages)
    all_required_passed = all(s.status == "passed" for s in stages if s.required)

    if failed_required:
        state.assert_transition(change.status, "verification_failed")
        change.status = "verification_failed"
        change.status_reason = f"CI 必需验证阶段失败：{stage}"
        await change_repo.update(change)
        await event_repo.add(
            change_id,
            actor_type="system",
            action="status_changed",
            from_status="verifying",
            to_status="verification_failed",
            payload={"reason": change.status_reason},
        )
        await session.commit()
        await notify_change_creator(
            session,
            change,
            title="变更验证失败",
            content=(
                f"**变更单**\n{change.change_no}\n"
                f"**标题**\n{change.title}\n"
                f"**原因**\n{change.status_reason}"
            ),
            template="red",
            scene="verification_failed",
        )
        return change

    if all_required_passed:
        state.assert_transition(change.status, "pending_gate")
        change.status = "pending_gate"
        change.status_reason = "验证通过，进入门禁裁决"
        await change_repo.update(change)
        await event_repo.add(
            change_id,
            actor_type="system",
            action="status_changed",
            from_status="verifying",
            to_status="pending_gate",
            payload={"reason": change.status_reason},
        )
        await session.flush()
        await gate_service.evaluate_and_apply_gate(
            session, change, decision_type="initial", actor_type="system",
        )
        await session.commit()
        logger.info(
            "Change verification passed and gate evaluated",
            extra={"change_id": change_id, "final_status": change.status},
        )
        await notify_gate_result(session, change)
        return change

    await session.commit()
    logger.info(
        "CI stage updated",
        extra={"change_id": change_id, "stage": stage, "stage_status": stage_row.status},
    )
    return change


async def notify_gate_result(session: AsyncSession, change: ChangeRequest) -> None:
    """验证/确认通过后按门禁结果通知创建人。"""
    if change.status == "pending_approval":
        title, template = "变更待人工审批", "orange"
    elif change.status == "frozen":
        title, template = "变更已被冻结", "red"
    elif change.status == "approved":
        title, template = "变更已放行", "green"
    else:
        return
    await notify_change_creator(
        session,
        change,
        title=title,
        content=(
            f"**变更单**\n{change.change_no}\n"
            f"**标题**\n{change.title}\n"
            f"**判定级别**\n{change.determined_type} / 风险 {change.risk_level}\n"
            f"**门禁结论**\n{change.status_reason or '-'}\n"
            f"**灰度阶梯**\n{change.gray_scale}\n"
            f"**观察时长**\n{change.observe_secs}s"
        ),
        template=template,
        scene=f"gate_{change.status}",
    )
