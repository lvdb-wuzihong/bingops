"""解冻配额队列放行（docs/change-management-design.md §7.3/§15.1）。

每日默认 5 个（UTC 日期），FIFO 放行；事务级 advisory lock 防多副本超发；
放行前再次评估预算/故障条件，不满足退回 frozen；高优先级插队走审批并写配额。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.config import settings
from bingops.models.change.event import QuotaUsage
from bingops.models.change.request import ChangeRequest
from bingops.repositories.change.approval_repo import QuotaUsageRepo
from bingops.repositories.change.request_repo import ChangeEventRepo, ChangeRequestRepo
from bingops.services.change import gate_service, state
from bingops.services.change.constants import UNFREEZE_QUOTA_KEY
from bingops.services.change.gate import GateDecision
from bingops.services.change.providers.notifier import notify_change_creator

logger = logging.getLogger(f"bingops.{__name__}")


def _decision_payload(decision: GateDecision, decision_id: int) -> dict:
    return {
        "decision_id": decision_id,
        "approved": decision.approved,
        "target_status": decision.target_status,
        "reason": decision.reason,
        "rules_triggered": decision.rules_triggered,
    }


async def release_queued_changes(
    session: AsyncSession, now: datetime | None = None,
) -> int:
    """按每日配额 FIFO 放行 queued 变更，返回本次放行数量。"""
    moment = now or datetime.now(UTC)
    today = moment.date()
    # 事务级 advisory lock（按 quota_key）防止多副本重复放行
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": UNFREEZE_QUOTA_KEY},
    )
    usage_repo = QuotaUsageRepo(session)
    used = await usage_repo.count_usage(UNFREEZE_QUOTA_KEY, today)
    remaining = settings.change_daily_unfreeze_quota - used
    if remaining <= 0:
        return 0

    request_repo = ChangeRequestRepo(session)
    queued = await request_repo.list_queued_for_update()
    if not queued:
        return 0

    event_repo = ChangeEventRepo(session)
    released_changes: list[ChangeRequest] = []
    released = 0

    for change in queued:
        if released >= remaining:
            break
        decision = await gate_service.compute_gate_decision(session, change, moment)
        if decision.target_status in ("frozen", "pending_approval"):
            # 预算再次不足/故障 → 退回冻结；高风险需审批 → 挂审批（不消耗配额）
            if decision.target_status == "frozen":
                decision_row = await gate_service.save_gate_decision(
                    session, change.id, decision, "recheck",
                )
                await event_repo.add(
                    change.id,
                    actor_type="system",
                    action="gate_decided",
                    payload=_decision_payload(decision, decision_row.id),
                )
                old_status = change.status
                state.assert_transition(old_status, "frozen")
                change.status = "frozen"
                change.frozen_at = moment
                change.status_reason = decision.reason
                await request_repo.update(change)
                await event_repo.add(
                    change.id,
                    actor_type="system",
                    action="status_changed",
                    from_status=old_status,
                    to_status="frozen",
                    payload={"reason": change.status_reason},
                )
            else:
                await gate_service.apply_gate_decision(
                    session,
                    change,
                    decision,
                    decision_type="recheck",
                    actor_type="system",
                    now=moment,
                )
            continue

        # 配额放行：写配额使用 + quota_release 决策 + 状态转 approved
        await usage_repo.create(QuotaUsage(
            quota_key=UNFREEZE_QUOTA_KEY,
            usage_date=today,
            change_id=change.id,
        ))
        decision_row = await gate_service.save_gate_decision(
            session, change.id, decision, "quota_release",
        )
        await event_repo.add(
            change.id,
            actor_type="system",
            action="gate_decided",
            payload=_decision_payload(decision, decision_row.id),
        )
        old_status = change.status
        state.assert_transition(old_status, "approved")
        change.status = "approved"
        change.approved_at = moment
        change.status_reason = "每日解冻配额放行"
        if decision.gray_scale:
            change.gray_scale = list(decision.gray_scale)
        change.observe_secs = decision.observe_secs
        await request_repo.update(change)
        await event_repo.add(
            change.id,
            actor_type="system",
            action="status_changed",
            from_status=old_status,
            to_status="approved",
            payload={"reason": change.status_reason},
        )
        released += 1
        released_changes.append(change)

    await session.commit()
    if released:
        logger.info(
            "Queued changes released by quota",
            extra={"released": released, "usage_date": str(today)},
        )
        for change in released_changes:
            await notify_change_creator(
                session,
                change,
                title="变更已按配额放行",
                content=(
                    f"**变更单**\n{change.change_no}\n"
                    f"**标题**\n{change.title}\n"
                    f"**放行说明**\n{change.status_reason}\n"
                    f"**灰度阶梯**\n{change.gray_scale}\n"
                    f"**观察时长**\n{change.observe_secs}s"
                ),
                template="green",
                scene="quota_release",
            )
    return released
