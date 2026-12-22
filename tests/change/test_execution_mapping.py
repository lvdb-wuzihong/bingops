"""外部 CI/CD 执行回调状态映射单测（full / gray 模式）。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from bingops.core.exceptions import ValidationError
from bingops.services.change.execution_service import _resolve_change_status


@dataclass
class _Exec:
    rollout_mode: str


def test_full_rollout_maps_running_to_executing() -> None:
    execution = _Exec(rollout_mode="full")
    assert _resolve_change_status(execution, "running") == "executing"
    assert _resolve_change_status(execution, "succeeded") == "succeeded"
    assert _resolve_change_status(execution, "failed") == "failed"


def test_full_rollout_rejects_gray_observing() -> None:
    execution = _Exec(rollout_mode="full")
    with pytest.raises(ValidationError):
        _resolve_change_status(execution, "observing")


def test_gray_rollout_keeps_gray_states() -> None:
    execution = _Exec(rollout_mode="gray")
    assert _resolve_change_status(execution, "running") == "graying"
    assert _resolve_change_status(execution, "observing") == "observing"
    assert _resolve_change_status(execution, "succeeded") == "succeeded"
    assert _resolve_change_status(execution, "rolled_back") == "rolled_back"
