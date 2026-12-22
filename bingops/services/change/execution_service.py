"""外部 CI/CD 变更执行回调编排（provider 无关，不绑定 runner/job_executions）。

流程：
1. 门禁放行（approved）后，CI/CD 发布流水线开始执行，调用 register 登记 execution
   → 变更状态进入 graying；
2. 发布过程中上报阶段/灰度比例/观察态（running/observing）；
3. 上报终态（succeeded/failed/rolled_back/cancelled）→ 变更单落到对应终态。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.exceptions import ConflictError, NotFoundError, ValidationError
from bingops.models.change.execution import ChangeExecution, ChangeExecutionEvent
from bingops.models.change.request import ChangeRequest
from bingops.repositories.change.request_repo import (
    ChangeEventRepo,
    ChangeExecutionEventRepo,
    ChangeExecutionRepo,
    ChangeRequestRepo,
)
from bingops.schemas.change.verification import (
    ExecutionEventReport,
    ExecutionRegisterRequest,
)
from bingops.services.change import state
from bingops.services.change.providers.notifier import notify_change_creator

logger = logging.getLogger(f"bingops.{__name__}")

TERMINAL_EXECUTION_STATUSES = ("succeeded", "failed", "rolled_back", "cancelled")

_REPORT_TO_CHANGE_STATUS = {
    "succeeded": "succeeded",
    "failed": "failed",
    "rolled_back": "rolled_back",
    "cancelled": "cancelled",
}


def _resolve_change_status(execution: ChangeExecution, report_status: str) -> str:
    """上报状态映射到变更状态（full 模式→executing；gray 模式→graying/observing）。"""
    if report_status == "running":
        return "graying" if execution.rollout_mode == "gray" else "executing"
    if report_status == "observing":
        if execution.rollout_mode != "gray":
            raise ValidationError(
                "observing report is only valid for rollout_mode=gray; "
                "current full rollout does not support gray stages"
            )
        return "observing"
    return _REPORT_TO_CHANGE_STATUS[report_status]


async def _get_change_for_update(session: AsyncSession, change_id: int) -> ChangeRequest:
    change = await ChangeRequestRepo(session).get_for_update(change_id)
    if change is None:
        raise NotFoundError("ChangeRequest", str(change_id))
    return change


async def register_execution(
    session: AsyncSession, change_id: int, payload: ExecutionRegisterRequest,
) -> tuple[ChangeExecution, ChangeRequest]:
    """登记外部 CI/CD 执行（幂等：相同 provider+external_ref 返回已有记录）。"""
    change = await _get_change_for_update(session, change_id)
    exec_repo = ChangeExecutionRepo(session)
    existing = await exec_repo.get_by_external_ref(
        change_id, payload.provider, payload.external_ref,
    )
    if existing is not None:
        return existing, change

    if change.status != "approved":
        raise ValidationError(
            f"change must be approved before execution registration (status={change.status})"
        )
    active = await exec_repo.get_active_by_change(change_id)
    if active is not None:
        raise ConflictError(
            "ChangeExecution", f"change {change_id} already has active execution {active.id}"
        )

    now = datetime.now(UTC)
    execution = await exec_repo.create(ChangeExecution(
        change_id=change_id,
        provider=payload.provider,
        rollout_mode=payload.rollout_mode,
        external_ref=payload.external_ref,
        external_url=payload.external_url,
        status="running",
        gray_percent=payload.gray_percent,
        summary=payload.summary,
        metadata_json=payload.metadata,
        started_at=now,
    ))
    await ChangeExecutionEventRepo(session).create(ChangeExecutionEvent(
        execution_id=execution.id,
        status="running",
        gray_percent=payload.gray_percent,
        summary=payload.summary,
        payload=payload.metadata,
    ))

    old_status = change.status
    target_status = "graying" if payload.rollout_mode == "gray" else "executing"
    state.assert_transition(old_status, target_status)
    change.status = target_status
    if target_status == "graying":
        change.status_reason = f"外部灰度执行中（{payload.provider}:{payload.external_ref}）"
    else:
        change.status_reason = f"外部全量发布中（{payload.provider}:{payload.external_ref}）"
    await ChangeRequestRepo(session).update(change)

    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change_id,
        actor_type="system",
        action="execution_registered",
        payload={
            "execution_id": execution.id,
            "provider": payload.provider,
            "rollout_mode": payload.rollout_mode,
            "external_ref": payload.external_ref,
            "external_url": payload.external_url,
        },
    )
    await event_repo.add(
        change_id,
        actor_type="system",
        action="status_changed",
        from_status=old_status,
        to_status=target_status,
        payload={"reason": change.status_reason},
    )
    await session.commit()
    logger.info(
        "Change execution registered",
        extra={
            "change_id": change_id,
            "execution_id": execution.id,
            "provider": payload.provider,
        },
    )
    return execution, change


async def report_execution_event(
    session: AsyncSession,
    change_id: int,
    execution_id: int,
    payload: ExecutionEventReport,
) -> tuple[ChangeExecution, ChangeRequest]:
    """上报执行阶段/终态（终态不可改写；同终态重复上报幂等）。"""
    change = await _get_change_for_update(session, change_id)
    exec_repo = ChangeExecutionRepo(session)
    execution = await exec_repo.get_by_id(execution_id)
    if execution is None or execution.change_id != change_id:
        raise NotFoundError("ChangeExecution", str(execution_id))

    if execution.status in TERMINAL_EXECUTION_STATUSES:
        if payload.status == execution.status:
            return execution, change
        raise ValidationError(
            f"execution {execution_id} already terminal ({execution.status}); cannot overwrite"
        )
    target_status = _resolve_change_status(execution, payload.status)

    now = datetime.now(UTC)
    await ChangeExecutionEventRepo(session).create(ChangeExecutionEvent(
        execution_id=execution.id,
        status=payload.status,
        gray_percent=payload.gray_percent,
        summary=payload.summary,
        report_url=payload.report_url,
        payload=payload.metadata,
    ))

    execution.status = payload.status
    if payload.gray_percent is not None:
        execution.gray_percent = payload.gray_percent
    if payload.summary is not None:
        execution.summary = payload.summary
    if payload.metadata:
        execution.metadata_json = {
            **(execution.metadata_json or {}),
            **payload.metadata,
        }
    if payload.status in TERMINAL_EXECUTION_STATUSES:
        execution.finished_at = now
    await exec_repo.update(execution)

    old_status = change.status
    # 同状态（executing 继续全量发布 / graying / observing）不迁移状态
    if target_status != old_status:
        state.assert_transition(old_status, target_status)
        change.status = target_status
        change.status_reason = (
            f"外部执行上报 {payload.status}"
            f"（{execution.provider}:{execution.external_ref}）"
        )
        if payload.summary:
            change.status_reason += f"：{payload.summary[:200]}"
        await ChangeRequestRepo(session).update(change)

    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change_id,
        actor_type="system",
        action="execution_reported",
        payload={
            "execution_id": execution.id,
            "status": payload.status,
            "gray_percent": payload.gray_percent,
            "summary": payload.summary,
            "report_url": payload.report_url,
        },
    )
    if target_status != old_status:
        await event_repo.add(
            change_id,
            actor_type="system",
            action="status_changed",
            from_status=old_status,
            to_status=target_status,
            payload={"reason": change.status_reason},
        )
    await session.commit()
    logger.info(
        "Change execution event reported",
        extra={
            "change_id": change_id,
            "execution_id": execution_id,
            "execution_status": payload.status,
            "change_status": change.status,
        },
    )
    if payload.status in TERMINAL_EXECUTION_STATUSES:
        title_map = {
            "succeeded": "变更发布成功",
            "failed": "变更发布失败",
            "rolled_back": "变更已回滚",
            "cancelled": "变更发布已取消",
        }
        template_map = {
            "succeeded": "green",
            "failed": "red",
            "rolled_back": "orange",
            "cancelled": "grey",
        }
        await notify_change_creator(
            session,
            change,
            title=title_map[payload.status],
            content=(
                f"**变更单**\n{change.change_no}\n"
                f"**标题**\n{change.title}\n"
                f"**执行平台**\n{execution.provider}:{execution.external_ref}\n"
                f"**结果**\n{payload.status}\n"
                f"**摘要**\n{payload.summary or '-'}"
            ),
            template=template_map[payload.status],
            scene=f"execution_{payload.status}",
        )
    return execution, change
