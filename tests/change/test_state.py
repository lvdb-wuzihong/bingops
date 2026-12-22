"""状态机单测（docs/change-management-design.md §16.4）。"""

from __future__ import annotations

import pytest

from bingops.core.exceptions import ValidationError
from bingops.services.change.state import (
    assert_transition,
    can_transition,
    is_terminal,
)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("created", "collecting"),
        ("created", "verifying"),
        ("collecting", "pending_confirmation"),
        ("pending_confirmation", "verifying"),
        ("pending_confirmation", "pending_gate"),
        ("verifying", "pending_gate"),
        ("pending_gate", "approved"),
        ("pending_gate", "pending_approval"),
        ("pending_gate", "frozen"),
        ("pending_approval", "approved"),
        ("pending_approval", "rejected"),
        ("frozen", "queued"),
        ("frozen", "pending_approval"),
        ("queued", "approved"),
        ("queued", "frozen"),
        ("queued", "pending_approval"),
        ("approved", "executing"),
        ("approved", "graying"),
        ("executing", "succeeded"),
        ("executing", "failed"),
        ("executing", "rolled_back"),
        ("executing", "cancelled"),
        ("graying", "observing"),
        ("graying", "succeeded"),
        ("graying", "cancelled"),
        ("observing", "succeeded"),
        ("observing", "cancelled"),
    ],
)
def test_legal_transitions(current: str, target: str) -> None:
    assert can_transition(current, target)
    assert_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("created", "approved"),
        ("pending_confirmation", "approved"),
        ("collecting", "verifying"),
        ("verifying", "approved"),
        ("pending_approval", "graying"),
        ("approved", "pending_approval"),
        ("executing", "observing"),
        ("failed", "approved"),
        ("rejected", "pending_approval"),
        ("cancelled", "pending_approval"),
        ("verification_failed", "pending_gate"),
        ("succeeded", "failed"),
    ],
)
def test_illegal_transitions(current: str, target: str) -> None:
    assert not can_transition(current, target)
    with pytest.raises(ValidationError):
        assert_transition(current, target)


def test_terminal_statuses() -> None:
    terminal = (
        "verification_failed", "succeeded", "rolled_back",
        "failed", "rejected", "cancelled",
    )
    for status in terminal:
        assert is_terminal(status)
    for status in (
        "approved", "pending_approval", "frozen", "queued",
        "collecting", "pending_confirmation",
        "executing", "graying", "observing",
    ):
        assert not is_terminal(status)


def test_unknown_status_raises() -> None:
    with pytest.raises(ValidationError):
        assert_transition("unknown", "approved")
    with pytest.raises(ValidationError):
        assert_transition("created", "unknown")
