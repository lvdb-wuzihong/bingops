"""门禁决策纯逻辑单测（docs/change-management-design.md §16.3）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bingops.services.change.budget import AppBudgetInput, SloTarget, compute_budget
from bingops.services.change.gate import (
    GateConfig,
    GateInput,
    adjust_gray_scale,
    evaluate_gate,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _budget(remaining_ratio: float, *, last_incident_at=None, failures: int = 0):
    """构造指定剩余比例的单应用预算结果（target 0.999, 30d: allowed=43.2）。"""
    consumed = (1 - remaining_ratio) * 43.2
    cfg = SloTarget(1, 0.999, "rolling_30d")
    return compute_budget(
        cfg,
        AppBudgetInput(
            1,
            consumed_downtime_minutes=consumed,
            last_incident_at=last_incident_at,
            consecutive_failed_changes=failures,
        ),
        now=NOW,
    )


def test_emergency_fast_path() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="emergency", risk_level="high", requires_approval=False),
        [_budget(0.0)],
        now=NOW,
    )
    assert decision.approved is True
    assert decision.target_status == "approved"
    assert decision.gray_scale == [50, 100]
    assert decision.observe_secs == 60
    assert decision.require_approval is False
    assert "emergency_fast_path" in decision.rules_triggered


def test_incident_within_pause_window_freezes() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [_budget(1.0, last_incident_at=NOW - timedelta(minutes=30))],
        now=NOW,
    )
    assert decision.approved is False
    assert decision.target_status == "frozen"
    assert "incident_pause" in decision.rules_triggered


def test_incident_older_than_window_does_not_freeze() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [_budget(1.0, last_incident_at=NOW - timedelta(minutes=61))],
        now=NOW,
    )
    assert decision.target_status == "approved"


def test_budget_exhausted_freezes() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [_budget(0.19)],
        now=NOW,
    )
    assert decision.approved is False
    assert decision.target_status == "frozen"
    assert decision.require_approval is True
    assert "budget_freeze" in decision.rules_triggered


def test_budget_conservative_mode_low_risk_auto() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [_budget(0.30)],
        now=NOW,
    )
    assert decision.approved is True
    assert decision.target_status == "approved"
    assert decision.gray_scale == [5, 10, 30, 100]
    assert decision.observe_secs == 600
    assert decision.require_approval is False
    assert "conservative_gray" in decision.rules_triggered


def test_budget_conservative_mode_high_risk_requires_approval() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="high", requires_approval=True),
        [_budget(0.30)],
        now=NOW,
    )
    assert decision.target_status == "pending_approval"
    assert decision.require_approval is True
    assert decision.gray_scale[0] == 5


def test_budget_standard_mode_default_gray_by_type() -> None:
    standard = evaluate_gate(
        GateInput(determined_type="standard", risk_level="low", requires_approval=False),
        [_budget(0.80)],
        now=NOW,
    )
    assert standard.gray_scale == [10, 30, 100]
    assert standard.observe_secs == 300
    assert "standard_gray" in standard.rules_triggered

    normal = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [_budget(0.80)],
        now=NOW,
    )
    assert normal.gray_scale == [5, 10, 30, 100]


def test_consecutive_failures_force_downgrade() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [_budget(0.80, failures=2)],
        now=NOW,
    )
    assert decision.gray_scale == [5, 10, 30, 100]
    assert decision.observe_secs == 600
    assert "consecutive_failure_downgrade" in decision.rules_triggered


def test_multi_app_takes_worst_budget() -> None:
    budgets = [_budget(0.80), _budget(0.10)]
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        budgets,
        now=NOW,
    )
    assert decision.target_status == "frozen"


def test_no_slo_config_records_rule() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [],
        now=NOW,
    )
    assert decision.target_status == "approved"
    assert "no_slo_config" in decision.rules_triggered
    assert decision.budget_snapshot["has_slo"] is False


def test_requires_approval_flag_triggers_pending_approval() -> None:
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="medium", requires_approval=True),
        [_budget(0.80)],
        now=NOW,
    )
    assert decision.target_status == "pending_approval"
    assert decision.require_approval is True


@pytest.mark.parametrize(
    ("original", "min_start", "expected"),
    [
        ([10, 30, 100], 5, [5, 10, 30, 100]),
        ([5, 10, 30, 100], 5, [5, 10, 30, 100]),
        ([], 5, [5, 10, 50, 100]),
        ([10, 30, 100], 20, [20, 30, 100]),
        ([50, 100], 100, [100]),
    ],
)
def test_adjust_gray_scale(original, min_start, expected) -> None:
    assert adjust_gray_scale(original, min_start) == expected


def test_custom_gate_config_thresholds() -> None:
    cfg = GateConfig(freeze_threshold=0.10, conservative_threshold=0.40)
    decision = evaluate_gate(
        GateInput(determined_type="normal", risk_level="low", requires_approval=False),
        [_budget(0.15)],
        now=NOW,
        config=cfg,
    )
    assert decision.target_status == "approved"
    assert decision.gray_scale == [5, 10, 30, 100]
