"""变更审批、解冻特批与插队申请编排（docs/change-management-design.md §7.3/§8）。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.config import settings
from bingops.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from bingops.models.change.event import QuotaUsage
from bingops.models.change.gate import ChangeApproval
from bingops.models.change.request import ChangeRequest
from bingops.models.user import User
from bingops.repositories.change.approval_repo import ChangeApprovalRepo, QuotaUsageRepo
from bingops.repositories.change.request_repo import ChangeEventRepo, ChangeRequestRepo
from bingops.services.change import gate_service, state
from bingops.services.change.constants import UNFREEZE_QUOTA_KEY
from bingops.services.change.gate import GateDecision
from bingops.services.change.permissions import user_has_permission, user_permission_codes
from bingops.services.change.providers.notifier import notify_change_creator

logger = logging.getLogger(f"bingops.{__name__}")


async def list_approvals(
    session: AsyncSession,
    user: User,
    *,
    status: str | None = None,
    approval_type: str | None = None,
    change_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    """审批任务列表（待审列表按用户权限过滤，或签）。

    返回已序列化响应（含关联变更单号/标题/状态）。
    """
    required_permissions: list[str] | None = None
    if status == "pending" and not user.is_superuser:
        required_permissions = sorted(user_permission_codes(user))
    rows, total = await ChangeApprovalRepo(session).list_approvals(
        status=status,
        approval_type=approval_type,
        change_id=change_id,
        required_permissions=required_permissions,
        page=page,
        page_size=page_size,
    )
    from bingops.schemas.change.approval import approval_to_response

    return [approval_to_response(approval, change) for approval, change in rows], total


async def decide_approval(
    session: AsyncSession,
    approval_id: int,
    action: str,
    operator: User,
    comment: str | None = None,
) -> tuple[ChangeApproval, ChangeRequest]:
    """审批同意/拒绝（禁止自批；与状态迁移同事务）。"""
    if action not in ("approve", "reject"):
        raise ValidationError(f"action must be approve or reject, got {action}")

    approval_repo = ChangeApprovalRepo(session)
    approval = await approval_repo.get_by_id(approval_id)
    if approval is None:
        raise NotFoundError("ChangeApproval", str(approval_id))
    change_repo = ChangeRequestRepo(session)
    change = await change_repo.get_for_update(approval.change_id)
    if change is None:
        raise NotFoundError("ChangeRequest", str(approval.change_id))
    # 行锁后重读审批，防止并发重复决策
    approval = await approval_repo.get_by_id(approval_id)
    if approval is None:
        raise NotFoundError("ChangeApproval", str(approval_id))
    if approval.status != "pending":
        raise ValidationError(f"approval is not pending (status={approval.status})")
    if not user_has_permission(operator, approval.required_permission):
        raise PermissionDeniedError(f"Missing permission: {approval.required_permission}")
    if not operator.is_superuser and (
        operator.id == change.creator_id
        or (approval.requested_by is not None and operator.id == approval.requested_by)
    ):
        raise PermissionDeniedError("Creator/requester cannot approve their own change")

    now = datetime.now(UTC)
    approved = action == "approve"
    approval.status = "approved" if approved else "rejected"
    approval.decided_by = operator.id
    approval.decided_at = now
    approval.comment = comment
    await approval_repo.update(approval)

    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change.id,
        actor_type="user",
        actor_id=operator.id,
        action="approval_decided",
        payload={
            "approval_id": approval.id,
            "approval_type": approval.approval_type,
            "decision": approval.status,
            "comment": comment,
        },
    )

    approval_type = approval.approval_type
    if approval_type == "high_risk":
        target = "approved" if approved else "rejected"
        old_status = change.status
        state.assert_transition(old_status, target)
        change.status = target
        change.status_reason = (
            "高风险审批通过" if approved else "高风险审批被拒绝"
        )
        if approved:
            change.approved_at = now
        await change_repo.update(change)
        await event_repo.add(
            change.id,
            actor_type="user",
            actor_id=operator.id,
            action="status_changed",
            from_status=old_status,
            to_status=target,
            payload={"reason": change.status_reason},
        )
    elif approval_type == "unfreeze":
        old_status = change.status
        if approved:
            state.assert_transition(old_status, "approved")
            change.status = "approved"
            change.approved_at = now
            change.status_reason = "解冻特批通过（单次放行，不占用每日配额）"
            await change_repo.update(change)
            await event_repo.add(
                change.id,
                actor_type="user",
                actor_id=operator.id,
                action="status_changed",
                from_status=old_status,
                to_status="approved",
                payload={"reason": change.status_reason},
            )
            await gate_service.save_gate_decision(
                session,
                change.id,
                GateDecision(
                    approved=True,
                    target_status="approved",
                    reason=change.status_reason,
                    gray_scale=list(change.gray_scale or []),
                    observe_secs=(
                        change.observe_secs or settings.change_default_observe_secs
                    ),
                    require_approval=False,
                    rules_triggered=["unfreeze"],
                    budget_snapshot={},
                ),
                "unfreeze",
            )
        else:
            state.assert_transition(old_status, "frozen")
            change.status = "frozen"
            change.status_reason = "解冻申请被拒绝"
            if change.frozen_at is None:
                change.frozen_at = now
            await change_repo.update(change)
            await event_repo.add(
                change.id,
                actor_type="user",
                actor_id=operator.id,
                action="status_changed",
                from_status=old_status,
                to_status="frozen",
                payload={"reason": change.status_reason},
            )
    elif approval_type == "priority_jump":
        old_status = change.status
        if approved:
            state.assert_transition(old_status, "approved")
            change.status = "approved"
            change.approved_at = now
            change.status_reason = "高优先级插队审批通过"
            await change_repo.update(change)
            await event_repo.add(
                change.id,
                actor_type="user",
                actor_id=operator.id,
                action="status_changed",
                from_status=old_status,
                to_status="approved",
                payload={"reason": change.status_reason},
            )
            await QuotaUsageRepo(session).create(QuotaUsage(
                quota_key=UNFREEZE_QUOTA_KEY,
                usage_date=now.date(),
                change_id=change.id,
            ))
            await gate_service.save_gate_decision(
                session,
                change.id,
                GateDecision(
                    approved=True,
                    target_status="approved",
                    reason="高优先级插队放行",
                    gray_scale=list(change.gray_scale or []),
                    observe_secs=(
                        change.observe_secs or settings.change_default_observe_secs
                    ),
                    require_approval=False,
                    rules_triggered=["quota_release", "priority_jump"],
                    budget_snapshot={},
                ),
                "quota_release",
            )
        else:
            state.assert_transition(old_status, "queued")
            change.status = "queued"
            change.status_reason = "高优先级插队申请被拒绝，回到配额队列"
            await change_repo.update(change)
            await event_repo.add(
                change.id,
                actor_type="user",
                actor_id=operator.id,
                action="status_changed",
                from_status=old_status,
                to_status="queued",
                payload={"reason": change.status_reason},
            )
    elif approval_type == "emergency_retro":
        # 事后补录仅记录审计，不回滚已放行变更
        await event_repo.add(
            change.id,
            actor_type="user",
            actor_id=operator.id,
            action="emergency_retro_decided",
            payload={
                "approval_id": approval.id,
                "decision": approval.status,
                "comment": comment,
            },
        )
    else:
        raise ValidationError(f"unsupported approval_type: {approval_type}")

    # 清理同一变更其余挂起审批
    for other in await approval_repo.list_pending_for_change(change.id):
        if other.id != approval.id:
            other.status = "cancelled"
            await approval_repo.update(other)

    await session.commit()
    logger.info(
        "Change approval decided",
        extra={
            "approval_id": approval_id,
            "change_id": change.id,
            "approval_type": approval_type,
            "decision": approval.status,
            "approver_id": operator.id,
        },
    )
    await notify_change_creator(
        session,
        change,
        title="变更审批结果",
        content=(
            f"**变更单**\n{change.change_no}\n"
            f"**标题**\n{change.title}\n"
            f"**审批类型**\n{approval_type}\n"
            f"**审批结果**\n{approval.status}\n"
            f"**审批意见**\n{comment or '-'}\n"
            f"**变更状态**\n{change.status}"
        ),
        template="green" if approved else "red",
        scene="approval_decided",
    )
    return approval, change


async def create_unfreeze_request(
    session: AsyncSession, change_id: int, operator: User,
) -> ChangeApproval:
    """冻结变更申请解冻特批（frozen → pending_approval，创建 unfreeze 审批）。"""
    change = await _get_change_for_update(session, change_id)
    if change.status != "frozen":
        raise ValidationError(f"only frozen change can request unfreeze (status={change.status})")
    approval_repo = ChangeApprovalRepo(session)
    if await approval_repo.get_pending(change_id, "unfreeze") is not None:
        raise ConflictError("ChangeApproval", "unfreeze request already pending")
    old_status = change.status
    state.assert_transition(old_status, "pending_approval")
    change.status = "pending_approval"
    change.status_reason = "申请解冻特批"
    await ChangeRequestRepo(session).update(change)
    approval = await approval_repo.create(ChangeApproval(
        change_id=change_id,
        approval_type="unfreeze",
        required_permission="change:unfreeze",
        status="pending",
        requested_by=operator.id,
    ))
    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="unfreeze_requested",
        payload={"approval_id": approval.id},
    )
    await event_repo.add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="status_changed",
        from_status=old_status,
        to_status="pending_approval",
        payload={"reason": change.status_reason},
    )
    await session.commit()
    logger.info(
        "Change unfreeze requested",
        extra={"change_id": change_id, "approval_id": approval.id, "user_id": operator.id},
    )
    return approval


async def create_priority_jump_request(
    session: AsyncSession, change_id: int, operator: User,
) -> ChangeApproval:
    """queued 且 high_priority 申请插队（queued → pending_approval）。"""
    change = await _get_change_for_update(session, change_id)
    if change.status != "queued":
        raise ValidationError(
            f"only queued change can request priority jump (status={change.status})"
        )
    if not change.high_priority:
        raise ValidationError("priority jump requires high_priority=true")
    approval_repo = ChangeApprovalRepo(session)
    if await approval_repo.get_pending(change_id, "priority_jump") is not None:
        raise ConflictError("ChangeApproval", "priority jump request already pending")
    old_status = change.status
    state.assert_transition(old_status, "pending_approval")
    change.status = "pending_approval"
    change.status_reason = "申请高优先级插队"
    await ChangeRequestRepo(session).update(change)
    approval = await approval_repo.create(ChangeApproval(
        change_id=change_id,
        approval_type="priority_jump",
        required_permission="change:priority_jump",
        status="pending",
        requested_by=operator.id,
    ))
    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="priority_jump_requested",
        payload={"approval_id": approval.id},
    )
    await event_repo.add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="status_changed",
        from_status=old_status,
        to_status="pending_approval",
        payload={"reason": change.status_reason},
    )
    await session.commit()
    logger.info(
        "Change priority jump requested",
        extra={"change_id": change_id, "approval_id": approval.id, "user_id": operator.id},
    )
    return approval


async def _get_change_for_update(session: AsyncSession, change_id: int) -> ChangeRequest:
    change = await ChangeRequestRepo(session).get_for_update(change_id)
    if change is None:
        raise NotFoundError("ChangeRequest", str(change_id))
    return change
