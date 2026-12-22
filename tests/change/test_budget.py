"""错误预算计算单测（docs/change-management-design.md §16.2）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bingops.services.change.budget import (
    AppBudgetInput,
    SloTarget,
    compute_budget,
    window_minutes,
    worst_remaining_ratio,
)


def test_rolling_30d_999_budget() -> None:
    now = datetime(2026, 12, 21, tzinfo=UTC)
    cfg = SloTarget(business_app_id=1, target=0.999, window_type="rolling_30d")
    result = compute_budget(cfg, AppBudgetInput(1, consumed_downtime_minutes=25), now=now)
    assert result.window_minutes == 43200
    assert result.allowed_downtime_minutes == pytest.approx(43.2)
    assert result.remaining_ratio == pytest.approx((43.2 - 25) / 43.2)


def test_calendar_month_window_days() -> None:
    assert window_minutes("calendar_month", datetime(2026, 2, 10, tzinfo=UTC)) == 28 * 1440
    assert window_minutes("calendar_month", datetime(2026, 12, 1, tzinfo=UTC)) == 31 * 1440


def test_consumed_exceeding_budget_clamps_zero() -> None:
    now = datetime(2026, 12, 21, tzinfo=UTC)
    cfg = SloTarget(1, 0.999, "rolling_30d")
    result = compute_budget(cfg, AppBudgetInput(1, consumed_downtime_minutes=100), now=now)
    assert result.remaining_ratio == 0.0


def test_remaining_cannot_exceed_one() -> None:
    now = datetime(2026, 12, 21, tzinfo=UTC)
    cfg = SloTarget(1, 0.999, "rolling_30d")
    result = compute_budget(cfg, AppBudgetInput(1, consumed_downtime_minutes=-5), now=now)
    assert result.remaining_ratio == 1.0


def test_no_slo_config_passes_budget() -> None:
    result = compute_budget(None, AppBudgetInput(9, consumed_downtime_minutes=25))
    assert result.has_slo is False
    assert result.remaining_ratio == 1.0
    assert result.allowed_downtime_minutes == 0.0


def test_worst_remaining_uses_min_among_slo_only() -> None:
    now = datetime(2026, 12, 21, tzinfo=UTC)
    cfg = SloTarget(1, 0.999, "rolling_30d")
    first = compute_budget(cfg, AppBudgetInput(1, consumed_downtime_minutes=25), now=now)
    second = compute_budget(cfg, AppBudgetInput(2, consumed_downtime_minutes=40), now=now)
    no_slo = compute_budget(None, AppBudgetInput(3), now=now)
    assert worst_remaining_ratio([first, no_slo]) == pytest.approx(first.remaining_ratio)
    assert worst_remaining_ratio([first, second]) == pytest.approx(second.remaining_ratio)
    assert worst_remaining_ratio([no_slo]) == 1.0
