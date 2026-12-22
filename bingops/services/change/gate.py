"""门禁决策纯逻辑（docs/change-management-design.md §7.2）。

规则顺序（顺序不可变，命中即冻结/暂停）：
1. Emergency（系统判定）→ 快速放行 [50,100]/60s，放行后创建 emergency_retro；
2. 最近 N 分钟内有故障 → frozen；
3. 最差剩余预算 < 20% → frozen（可申请解冻特批）；
4. 剩余 20%~50% → 保守灰度（5% 起步、观察 ×2，高风险/需审批 → 审批）；
5. 剩余 >=50% → 标准灰度（按级别默认阶梯）；
6. 连续变更失败 >=2 → 强制降级灰度（5% 起步、观察 ×2）；
7. 需人工审批 → pending_approval；
8. 否则 approved。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from bingops.services.change.budget import BudgetResult, worst_remaining_ratio


@dataclass(frozen=True)
class GateConfig:
    """门禁参数（默认与 Settings 一致，可单测注入）。"""

    freeze_threshold: float = 0.20
    conservative_threshold: float = 0.50
    conservative_start_gray: int = 5
    conservative_observe_multiplier: int = 2
    consecutive_failure_threshold: int = 2
    incident_pause_minutes: int = 60
    gray_standard: tuple[int, ...] = (10, 30, 100)
    gray_normal: tuple[int, ...] = (5, 10, 30, 100)
    gray_emergency: tuple[int, ...] = (50, 100)
    emergency_observe_secs: int = 60
    default_observe_secs: int = 300


@dataclass(frozen=True)
class GateInput:
    """门禁输入（来自变更单与自动分级结果）。"""

    determined_type: str
    risk_level: str
    requires_approval: bool
    gray_scale: list[int] = field(default_factory=list)
    observe_secs: int = 0


@dataclass(frozen=True)
class GateDecision:
    """门禁决策结果。"""

    approved: bool
    target_status: str  # approved | pending_approval | frozen
    reason: str
    gray_scale: list[int] = field(default_factory=list)
    observe_secs: int = 0
    require_approval: bool = False
    rules_triggered: list[str] = field(default_factory=list)
    budget_snapshot: dict = field(default_factory=dict)


def adjust_gray_scale(original: list[int] | tuple[int, ...], min_start: int) -> list[int]:
    """以 min_start 起步并去重升序，确保以 100 结尾。"""
    if min_start >= 100:
        return [100]
    if not original:
        candidates = [min_start, min_start * 2, 50, 100]
    else:
        candidates = [min_start, *(int(v) for v in original if int(v) > min_start)]
    values = sorted({v for v in candidates if 0 < v <= 100})
    if not values or values[-1] != 100:
        values.append(100)
    return values


def _build_budget_snapshot(
    budgets: list[BudgetResult], rules: list[str],
) -> dict:
    has_slo = any(b.has_slo for b in budgets)
    last_incidents = [b.last_incident_at for b in budgets if b.last_incident_at is not None]
    return {
        "apps": [b.to_snapshot() for b in budgets],
        "has_slo": has_slo,
        "worst_remaining_ratio": round(worst_remaining_ratio(budgets), 6),
        "last_incident_at": (
            max(last_incidents).isoformat() if last_incidents else None
        ),
        "consecutive_failed_changes": max(
            (b.consecutive_failed_changes for b in budgets), default=0,
        ),
        "rules_triggered": list(rules),
    }


def evaluate_gate(
    data: GateInput,
    budgets: list[BudgetResult],
    *,
    now: datetime,
    config: GateConfig | None = None,
) -> GateDecision:
    """按固定规则顺序评估门禁（纯函数，不访问数据库/配置单例）。"""
    cfg = config or GateConfig()
    has_slo = any(b.has_slo for b in budgets)
    worst = worst_remaining_ratio(budgets)
    last_incident_at = max(
        (b.last_incident_at for b in budgets if b.last_incident_at is not None),
        default=None,
    )
    consecutive_fail = max((b.consecutive_failed_changes for b in budgets), default=0)

    base_rules = [] if has_slo else ["no_slo_config"]

    def _snapshot(rules: list[str]) -> dict:
        return _build_budget_snapshot(budgets, rules)

    # 规则 1：Emergency（已通过系统判定）→ 快速灰度，事后补录
    if data.determined_type == "emergency":
        rules = ["emergency_fast_path"]
        return GateDecision(
            approved=True,
            target_status="approved",
            reason="紧急变更（系统判定通过），快速放行并走事后补录",
            gray_scale=list(cfg.gray_emergency),
            observe_secs=cfg.emergency_observe_secs,
            require_approval=False,
            rules_triggered=rules,
            budget_snapshot=_snapshot(rules),
        )

    default_gray = (
        list(cfg.gray_standard) if data.determined_type == "standard"
        else list(cfg.gray_normal)
    )
    base_gray = list(data.gray_scale) if data.gray_scale else default_gray
    base_observe = (
        data.observe_secs if data.observe_secs > 0 else cfg.default_observe_secs
    )

    # 规则 2：最近 N 分钟内有故障 → 暂停
    if last_incident_at is not None:
        elapsed = now - last_incident_at
        if elapsed < timedelta(minutes=cfg.incident_pause_minutes):
            rules = [*base_rules, "incident_pause"]
            return GateDecision(
                approved=False,
                target_status="frozen",
                reason=f"最近 {cfg.incident_pause_minutes} 分钟内有故障，变更暂停",
                gray_scale=base_gray,
                observe_secs=base_observe,
                require_approval=False,
                rules_triggered=rules,
                budget_snapshot=_snapshot(rules),
            )

    # 规则 3：错误预算耗尽 → 冻结
    if has_slo and worst < cfg.freeze_threshold:
        rules = [*base_rules, "budget_freeze"]
        return GateDecision(
            approved=False,
            target_status="frozen",
            reason=f"错误预算耗尽（剩余 {worst * 100:.1f}%，低于冻结线），变更已冻结",
            gray_scale=base_gray,
            observe_secs=base_observe,
            require_approval=True,
            rules_triggered=rules,
            budget_snapshot=_snapshot(rules),
        )

    need_approval = bool(data.requires_approval or data.risk_level == "high")
    rules = list(base_rules)

    # 规则 4/5：预算紧张（20%~50%）保守模式 / 预算充足标准模式
    if has_slo and worst < cfg.conservative_threshold:
        gray = adjust_gray_scale(base_gray, cfg.conservative_start_gray)
        observe = base_observe * cfg.conservative_observe_multiplier
        rules.append("conservative_gray")
        reason = f"错误预算剩余 {worst * 100:.1f}%，启用保守灰度模式"
        require_approval = need_approval
        if data.risk_level == "high" or data.requires_approval:
            reason += "，高风险/需审批变更需人工确认"
    else:
        gray = base_gray
        observe = base_observe
        rules.append("standard_gray")
        if has_slo:
            reason = f"错误预算剩余 {worst * 100:.1f}%，标准灰度模式"
        else:
            reason = "未配置启用 SLO，标准灰度模式"
        require_approval = need_approval

    # 规则 6：连续变更失败 >= 阈值 → 强制降级灰度
    if consecutive_fail >= cfg.consecutive_failure_threshold:
        gray = adjust_gray_scale(gray, cfg.conservative_start_gray)
        observe = observe * cfg.conservative_observe_multiplier
        rules.append("consecutive_failure_downgrade")
        reason += f"，连续 {consecutive_fail} 次变更失败，自动降级灰度"

    # 规则 7/8：需人工审批 → pending_approval，否则 approved
    if require_approval:
        rules.append("require_approval")
        return GateDecision(
            approved=True,
            target_status="pending_approval",
            reason=f"{reason}，需人工审批",
            gray_scale=gray,
            observe_secs=observe,
            require_approval=True,
            rules_triggered=rules,
            budget_snapshot=_snapshot(rules),
        )
    return GateDecision(
        approved=True,
        target_status="approved",
        reason=reason,
        gray_scale=gray,
        observe_secs=observe,
        require_approval=False,
        rules_triggered=rules,
        budget_snapshot=_snapshot(rules),
    )
