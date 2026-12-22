"""门禁决策编排（docs/change-management-design.md §7）。

纯规则在 gate.py；本模块负责加载预算、保存不可变决策快照、应用状态迁移/审批挂载。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.config import settings
from bingops.models.change.gate import ChangeApproval, ChangeGateDecision
from bingops.models.change.request import ChangeRequest
from bingops.repositories.change.approval_repo import ChangeApprovalRepo, SloConfigRepo
from bingops.repositories.change.request_repo import (
    ChangeEventRepo,
    ChangeGateDecisionRepo,
    ChangeRequestRepo,
)
from bingops.services.change import impact_resolver, state
from bingops.services.change.budget import (
    AppBudgetInput,
    BudgetResult,
    SloTarget,
    compute_budget,
)
from bingops.services.change.gate import (
    GateConfig,
    GateDecision,
    GateInput,
    evaluate_gate,
)
from bingops.services.change.providers.budget import get_budget_provider

logger = logging.getLogger(f"bingops.{__name__}")


def _parse_gray(raw: str) -> tuple[int, ...]:
    return tuple(int(v.strip()) for v in raw.split(",") if v.strip())


def build_gate_config() -> GateConfig:
    """从 Settings 组装门禁参数。"""
    return GateConfig(
        freeze_threshold=settings.change_freeze_threshold,
        conservative_threshold=settings.change_conservative_threshold,
        conservative_start_gray=settings.change_conservative_start_gray,
        conservative_observe_multiplier=settings.change_conservative_observe_multiplier,
        consecutive_failure_threshold=settings.change_consecutive_failure_threshold,
        incident_pause_minutes=settings.change_incident_pause_minutes,
        gray_standard=_parse_gray(settings.change_gray_standard),
        gray_normal=_parse_gray(settings.change_gray_normal),
        gray_emergency=_parse_gray(settings.change_gray_emergency),
        emergency_observe_secs=settings.change_emergency_observe_secs,
        default_observe_secs=settings.change_default_observe_secs,
    )


async def load_budgets(
    session: AsyncSession, app_ids: list[int], now: datetime,
) -> list[BudgetResult]:
    """加载各业务应用预算结果（BudgetProvider 失败向上抛出，由调用方降级）。"""
    unique_ids = sorted(set(app_ids))
    if not unique_ids:
        return []
    configs = await SloConfigRepo(session).list_enabled()
    config_by_app = {
        cfg.business_app_id: cfg for cfg in configs if cfg.business_app_id in unique_ids
    }
    provider = get_budget_provider()
    raw = await provider.get_status(session, unique_ids, now)
    results: list[BudgetResult] = []
    for app_id in unique_ids:
        data = raw.get(app_id) or AppBudgetInput(business_app_id=app_id)
        cfg = config_by_app.get(app_id)
        slo_target = (
            SloTarget(
                business_app_id=cfg.business_app_id,
                target=float(cfg.target),
                window_type=cfg.window_type,
            )
            if cfg is not None else None
        )
        results.append(compute_budget(slo_target, data, now))
    return results


def _degraded_decision(change: ChangeRequest, error: str) -> GateDecision:
    """Provider/门禁内部错误 → 降级人工审批（fail-open，不静默放行）。"""
    gray = list(change.gray_scale or [])
    observe = change.observe_secs or settings.change_default_observe_secs
    return GateDecision(
        approved=False,
        target_status="pending_approval",
        reason="门禁数据源不可用，降级为人工审批",
        gray_scale=gray,
        observe_secs=observe,
        require_approval=True,
        rules_triggered=["provider_degraded"],
        budget_snapshot={"error": error},
    )


async def compute_gate_decision(
    session: AsyncSession, change: ChangeRequest, now: datetime | None = None,
) -> GateDecision:
    """计算门禁决策（不落库）；Provider 异常时返回降级决策。"""
    moment = now or datetime.now(UTC)
    try:
        app_ids, _app_codes, _rids = await impact_resolver.collect_confirmed_scope(
            session, change.id,
        )
        budgets = await load_budgets(session, app_ids, moment)
        gate_input = GateInput(
            determined_type=change.determined_type,
            risk_level=change.risk_level,
            requires_approval=bool(change.requires_approval or change.risk_level == "high"),
            gray_scale=list(change.gray_scale or []),
            observe_secs=change.observe_secs or 0,
        )
        return evaluate_gate(
            gate_input, budgets, now=moment, config=build_gate_config(),
        )
    except Exception as exc:
        logger.exception(
            "Gate evaluation degraded to manual approval",
            extra={"change_id": change.id, "error_message": str(exc)},
        )
        return _degraded_decision(change, str(exc))


async def save_gate_decision(
    session: AsyncSession,
    change_id: int,
    decision: GateDecision,
    decision_type: str,
) -> ChangeGateDecision:
    """写入不可变门禁决策快照。"""
    return await ChangeGateDecisionRepo(session).create(ChangeGateDecision(
        change_id=change_id,
        decision_type=decision_type,
        approved=decision.approved,
        reason=decision.reason,
        gray_scale=list(decision.gray_scale),
        observe_secs=decision.observe_secs,
        require_approval=decision.require_approval,
        budget_snapshot=dict(decision.budget_snapshot),
        rules_triggered=list(decision.rules_triggered),
    ))


async def _ensure_pending_approval(
    session: AsyncSession,
    change_id: int,
    *,
    approval_type: str,
    required_permission: str,
) -> ChangeApproval:
    repo = ChangeApprovalRepo(session)
    existing = await repo.get_pending(change_id, approval_type)
    if existing is not None:
        return existing
    return await repo.create(ChangeApproval(
        change_id=change_id,
        approval_type=approval_type,
        required_permission=required_permission,
        status="pending",
        requested_by=None,
    ))


def _decision_payload(decision: GateDecision, decision_row: ChangeGateDecision) -> dict:
    return {
        "decision_id": decision_row.id,
        "approved": decision.approved,
        "target_status": decision.target_status,
        "reason": decision.reason,
        "gray_scale": decision.gray_scale,
        "observe_secs": decision.observe_secs,
        "require_approval": decision.require_approval,
        "rules_triggered": decision.rules_triggered,
    }


async def apply_gate_decision(
    session: AsyncSession,
    change: ChangeRequest,
    decision: GateDecision,
    *,
    decision_type: str = "initial",
    actor_type: str = "system",
    actor_id: int | None = None,
    now: datetime | None = None,
) -> ChangeGateDecision:
    """保存决策快照并应用状态迁移/审批挂载（不 commit，由调用方提交）。"""
    moment = now or datetime.now(UTC)
    decision_row = await save_gate_decision(session, change.id, decision, decision_type)
    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change.id,
        actor_type=actor_type,
        actor_id=actor_id,
        action="gate_decided",
        payload=_decision_payload(decision, decision_row),
    )

    old_status = change.status
    target = decision.target_status
    state.assert_transition(old_status, target)

    change.status = target
    change.status_reason = decision.reason
    if decision.gray_scale:
        change.gray_scale = list(decision.gray_scale)
    change.observe_secs = decision.observe_secs

    if target == "approved":
        change.approved_at = moment
        if "emergency_fast_path" in decision.rules_triggered:
            await _ensure_pending_approval(
                session,
                change.id,
                approval_type="emergency_retro",
                required_permission="change:retro",
            )
    elif target == "pending_approval":
        await _ensure_pending_approval(
            session,
            change.id,
            approval_type="high_risk",
            required_permission="change:approve",
        )
    elif target == "frozen":
        change.frozen_at = moment

    await ChangeRequestRepo(session).update(change)
    await event_repo.add(
        change.id,
        actor_type=actor_type,
        actor_id=actor_id,
        action="status_changed",
        from_status=old_status,
        to_status=target,
        payload={"reason": decision.reason},
    )
    return decision_row


async def evaluate_and_apply_gate(
    session: AsyncSession,
    change: ChangeRequest,
    *,
    decision_type: str = "initial",
    actor_type: str = "system",
    actor_id: int | None = None,
    now: datetime | None = None,
) -> tuple[GateDecision, ChangeGateDecision]:
    """计算并应用门禁决策（供验证通过后的 pending_gate 使用）。"""
    moment = now or datetime.now(UTC)
    decision = await compute_gate_decision(session, change, moment)
    decision_row = await apply_gate_decision(
        session,
        change,
        decision,
        decision_type=decision_type,
        actor_type=actor_type,
        actor_id=actor_id,
        now=moment,
    )
    return decision, decision_row
