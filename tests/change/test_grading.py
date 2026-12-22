"""自动分级纯逻辑单测（docs/change-management-design.md §16.1）。"""

from __future__ import annotations

import pytest

from bingops.services.change.grading import (
    AffectedApp,
    GradingFile,
    GradingInput,
    grade_change,
)


def _grade(**kwargs):
    base = {"declared_type": "normal", "fix_kind": "other"}
    base.update(kwargs)
    return grade_change(GradingInput(**base))


def test_config_only_is_standard() -> None:
    result = _grade(
        files=[GradingFile("app.yaml", "config", 10, 2)],
        declared_type="standard",
    )
    assert result.determined_type == "standard"
    assert result.risk_level == "low"
    assert result.requires_approval is False


def test_no_files_defaults_to_normal() -> None:
    result = _grade(files=[], declared_type="standard")
    assert result.determined_type == "normal"
    assert result.risk_level == "low"
    assert "no_files" in result.triggers


def test_code_file_upgrades_risk_medium() -> None:
    result = _grade(files=[GradingFile("main.py", "code", 3, 0)], declared_type="standard")
    assert result.determined_type == "normal"
    assert result.risk_level == "medium"


def test_schema_file_high_and_requires_approval() -> None:
    result = _grade(files=[GradingFile("migration.sql", "schema", 5, 0)])
    assert result.determined_type == "normal"
    assert result.risk_level == "high"
    assert result.requires_approval is True
    assert "schema_files" in result.triggers


def test_core_app_upgrades_to_high() -> None:
    result = _grade(
        files=[GradingFile("app.yaml", "config", 1, 0)],
        declared_type="standard",
        affected_apps=[AffectedApp("order", critical=True)],
    )
    assert result.determined_type == "normal"
    assert result.risk_level == "high"
    assert result.requires_approval is True
    assert "core_app" in result.triggers


def test_line_threshold_boundary() -> None:
    # 单文件恰好 500 行不升级；501 行升级；多文件合计超阈不升级
    at_limit = _grade(
        files=[GradingFile("big.yaml", "config", 500, 0)],
        declared_type="standard",
    )
    assert at_limit.determined_type == "standard"
    over_limit = _grade(
        files=[GradingFile("big.yaml", "config", 501, 0)],
        declared_type="standard",
    )
    assert over_limit.determined_type == "normal"
    assert over_limit.risk_level == "medium"
    multi = _grade(
        files=[
            GradingFile("a.yaml", "config", 300, 0),
            GradingFile("b.yaml", "config", 300, 0),
        ],
        declared_type="standard",
    )
    assert multi.determined_type == "standard"


def test_declared_normal_never_downgraded() -> None:
    result = _grade(files=[GradingFile("c.yaml", "config", 1, 0)], declared_type="normal")
    assert result.determined_type == "normal"
    assert "declared_normal_floor" in result.triggers


def test_declared_standard_cannot_downgrade_auto_result() -> None:
    result = _grade(files=[GradingFile("main.py", "code", 1, 0)], declared_type="standard")
    assert result.determined_type == "normal"
    assert result.risk_level == "medium"


@pytest.mark.parametrize(
    ("fix_kind", "has_p1", "expected", "requires"),
    [
        ("bugfix", True, "emergency", False),
        ("feature", True, "normal", False),
        ("bugfix", False, "normal", False),
        ("other", False, "normal", False),
    ],
)
def test_emergency_requires_bugfix_and_active_p1(
    fix_kind: str, has_p1: bool, expected: str, requires: bool,
) -> None:
    result = _grade(
        files=[GradingFile("main.py", "code", 1, 0)],
        declared_type="emergency",
        fix_kind=fix_kind,
        has_active_p1_incident=has_p1,
    )
    assert result.determined_type == expected
    assert result.requires_approval is requires


def test_emergency_fast_path_skips_approval_flag() -> None:
    result = _grade(
        files=[GradingFile("migration.sql", "schema", 1, 0)],
        declared_type="emergency",
        fix_kind="bugfix",
        has_active_p1_incident=True,
    )
    assert result.determined_type == "emergency"
    assert result.requires_approval is False
    assert result.to_snapshot()["threshold"]["line_upgrade_threshold"] == 500
