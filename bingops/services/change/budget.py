"""错误预算纯计算逻辑（按不可用时长口径，docs/change-management-design.md §7.1）。"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import UTC, date, datetime


@dataclass(frozen=True)
class SloTarget:
    """业务应用的 SLO 目标配置。"""

    business_app_id: int
    target: float
    window_type: str = "calendar_month"


@dataclass(frozen=True)
class AppBudgetInput:
    """单个业务应用的预算输入（来自 BudgetProvider）。"""

    business_app_id: int
    consumed_downtime_minutes: float = 0.0
    last_incident_at: datetime | None = None
    consecutive_failed_changes: int = 0


@dataclass(frozen=True)
class BudgetResult:
    """单个业务应用的预算计算结果。"""

    business_app_id: int
    has_slo: bool
    target: float | None = None
    window_type: str | None = None
    window_minutes: float = 0.0
    allowed_downtime_minutes: float = 0.0
    consumed_downtime_minutes: float = 0.0
    remaining_ratio: float = 1.0
    last_incident_at: datetime | None = None
    consecutive_failed_changes: int = 0

    def to_snapshot(self) -> dict:
        return {
            "business_app_id": self.business_app_id,
            "has_slo": self.has_slo,
            "target": self.target,
            "window_type": self.window_type,
            "window_minutes": self.window_minutes,
            "allowed_downtime_minutes": round(self.allowed_downtime_minutes, 4),
            "consumed_downtime_minutes": round(self.consumed_downtime_minutes, 4),
            "remaining_ratio": round(self.remaining_ratio, 6),
            "last_incident_at": (
                self.last_incident_at.isoformat() if self.last_incident_at is not None else None
            ),
            "consecutive_failed_changes": self.consecutive_failed_changes,
        }


def window_minutes(window_type: str, now: datetime | date | None = None) -> float:
    """窗口总分钟数：calendar_month 按当月天数；rolling_30d 固定 30×1440。"""
    if window_type == "rolling_30d":
        return float(30 * 1440)
    if window_type != "calendar_month":
        raise ValueError(f"unsupported window_type: {window_type}")
    moment = now or datetime.now(UTC)
    days = calendar.monthrange(moment.year, moment.month)[1]
    return float(days * 1440)


def compute_budget(
    config: SloTarget | None,
    data: AppBudgetInput,
    now: datetime | date | None = None,
) -> BudgetResult:
    """计算单应用错误预算；无启用 SLO 配置按不参与预算约束（remaining=1.0）。"""
    consumed = max(0.0, float(data.consumed_downtime_minutes or 0.0))
    consecutive = max(0, int(data.consecutive_failed_changes or 0))
    if config is None:
        return BudgetResult(
            business_app_id=data.business_app_id,
            has_slo=False,
            consumed_downtime_minutes=consumed,
            remaining_ratio=1.0,
            last_incident_at=data.last_incident_at,
            consecutive_failed_changes=consecutive,
        )

    target = float(config.target)
    if not (0.0 < target < 1.0):
        raise ValueError(f"SLO target must be in (0,1), got {target}")
    total = window_minutes(config.window_type, now)
    allowed = total * (1.0 - target)
    remaining = (allowed - consumed) / allowed
    remaining = min(1.0, max(0.0, remaining))
    return BudgetResult(
        business_app_id=data.business_app_id,
        has_slo=True,
        target=target,
        window_type=config.window_type,
        window_minutes=total,
        allowed_downtime_minutes=allowed,
        consumed_downtime_minutes=consumed,
        remaining_ratio=remaining,
        last_incident_at=data.last_incident_at,
        consecutive_failed_changes=consecutive,
    )


def worst_remaining_ratio(results: list[BudgetResult]) -> float:
    """多受影响应用取最差剩余比例；无启用 SLO 的应用不参与约束（恒 1.0）。"""
    constrained = [r.remaining_ratio for r in results if r.has_slo]
    if not constrained:
        return 1.0
    return min(constrained)
