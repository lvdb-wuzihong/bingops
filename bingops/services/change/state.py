"""变更单状态机（docs/change-management-design.md §5，服务层强校验）。"""

from __future__ import annotations

from bingops.core.exceptions import ValidationError

VALID_STATUSES = (
    "created",
    "collecting",
    "pending_confirmation",
    "verifying",
    "verification_failed",
    "pending_gate",
    "pending_approval",
    "frozen",
    "queued",
    "approved",
    "executing",
    "rejected",
    "cancelled",
    "graying",
    "observing",
    "succeeded",
    "rolled_back",
    "failed",
)

TRANSITIONS: dict[str, frozenset[str]] = {
    "created": frozenset({"collecting", "verifying", "cancelled"}),
    "collecting": frozenset({"pending_confirmation", "cancelled"}),
    "pending_confirmation": frozenset({"verifying", "pending_gate", "cancelled"}),
    "verifying": frozenset({"pending_gate", "verification_failed", "cancelled"}),
    "verification_failed": frozenset(),
    "pending_gate": frozenset({"pending_approval", "approved", "frozen", "rejected", "cancelled"}),
    "pending_approval": frozenset(
        {"approved", "rejected", "frozen", "queued", "cancelled"},
    ),
    "frozen": frozenset({"queued", "pending_approval", "cancelled"}),
    "queued": frozenset({"approved", "frozen", "pending_approval", "cancelled"}),
    # 全量发布执行中（当前 Jenkins helm 全量部署路径）；灰度态保留供未来灰度执行器使用
    "approved": frozenset({"executing", "graying"}),
    "executing": frozenset({"succeeded", "rolled_back", "failed", "cancelled"}),
    "graying": frozenset({"observing", "succeeded", "rolled_back", "failed", "cancelled"}),
    "observing": frozenset({"graying", "succeeded", "rolled_back", "failed", "cancelled"}),
    "succeeded": frozenset(),
    "rolled_back": frozenset(),
    "failed": frozenset(),
    "rejected": frozenset(),
    "cancelled": frozenset(),
}

TERMINAL_STATUSES = frozenset(
    {"verification_failed", "succeeded", "rolled_back", "failed", "rejected", "cancelled"},
)


def allowed_targets(current_status: str) -> frozenset[str]:
    """返回当前状态允许迁移到的目标状态集合。"""
    return TRANSITIONS.get(current_status, frozenset())


def can_transition(current_status: str, target_status: str) -> bool:
    """判断状态迁移是否合法。"""
    return target_status in allowed_targets(current_status)


def assert_transition(current_status: str, target_status: str) -> None:
    """强校验状态迁移；非法迁移抛 ValidationError。"""
    if current_status not in TRANSITIONS:
        raise ValidationError(f"Unknown change status: {current_status}")
    if target_status not in VALID_STATUSES:
        raise ValidationError(f"Unknown target status: {target_status}")
    if not can_transition(current_status, target_status):
        raise ValidationError(
            f"Invalid change status transition: {current_status} -> {target_status}"
        )


def is_terminal(status: str) -> bool:
    """是否终态（终态不可再流转）。"""
    return status in TERMINAL_STATUSES
