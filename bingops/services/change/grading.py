"""自动分级纯逻辑（docs/change-management-design.md §6）。

输入文件清单、受影响业务应用（含核心链路标记）、声明级别、fix_kind 与
是否存在活跃 P1+ 告警，输出不可人工降级的判定结果与原因快照。
"""

from __future__ import annotations

from dataclasses import dataclass, field

VALID_DECLARED_TYPES = ("standard", "normal", "emergency")
VALID_FIX_KINDS = ("bugfix", "feature", "other")
VALID_FILE_KINDS = ("config", "code", "schema", "other")

_TYPE_ORDER = {"standard": 0, "normal": 1}
_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


@dataclass(frozen=True)
class GradingFile:
    """单文件变更摘要。"""

    file_path: str
    file_kind: str
    additions: int = 0
    deletions: int = 0


@dataclass(frozen=True)
class AffectedApp:
    """受影响业务应用（critical = 核心链路）。"""

    name: str
    critical: bool = False
    app_id: int | None = None


@dataclass(frozen=True)
class GradingInput:
    """自动分级输入。"""

    files: list[GradingFile] = field(default_factory=list)
    affected_apps: list[AffectedApp] = field(default_factory=list)
    declared_type: str = "normal"
    fix_kind: str = "other"
    has_active_p1_incident: bool = False
    line_upgrade_threshold: int = 500


@dataclass(frozen=True)
class GradingResult:
    """自动分级结果（写入 grading_snapshot）。"""

    determined_type: str
    risk_level: str
    requires_approval: bool
    reasons: list[str] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)
    threshold: dict = field(default_factory=dict)

    def to_snapshot(self) -> dict:
        return {
            "determined_type": self.determined_type,
            "risk_level": self.risk_level,
            "requires_approval": self.requires_approval,
            "reasons": list(self.reasons),
            "triggers": list(self.triggers),
            "threshold": dict(self.threshold),
        }


def _max_type(current: str, candidate: str) -> str:
    return candidate if _TYPE_ORDER[candidate] > _TYPE_ORDER[current] else current


def _max_risk(current: str, candidate: str) -> str:
    return candidate if _RISK_ORDER[candidate] > _RISK_ORDER[current] else current


def grade_change(data: GradingInput) -> GradingResult:
    """按确定性规则自动分级。

    Raises:
        ValueError: declared_type / fix_kind / file_kind 不在枚举内。
    """
    if data.declared_type not in VALID_DECLARED_TYPES:
        raise ValueError(f"declared_type must be one of {VALID_DECLARED_TYPES}")
    if data.fix_kind not in VALID_FIX_KINDS:
        raise ValueError(f"fix_kind must be one of {VALID_FIX_KINDS}")
    for f in data.files:
        if f.file_kind not in VALID_FILE_KINDS:
            raise ValueError(f"file_kind must be one of {VALID_FILE_KINDS}")

    reasons: list[str] = []
    triggers: list[str] = []

    determined = "standard"
    risk = "low"
    requires_approval = False

    files = data.files
    if not files:
        determined = _max_type(determined, "normal")
        reasons.append("未提供文件信息，保守判定为 Normal")
        triggers.append("no_files")
    else:
        if all(f.file_kind == "config" for f in files):
            reasons.append("全部变更文件为配置文件，判定 Standard")
        if any(f.file_kind == "code" for f in files):
            determined = _max_type(determined, "normal")
            risk = _max_risk(risk, "medium")
            reasons.append("包含代码文件，至少 Normal / medium")
            triggers.append("code_files")
        if any(f.file_kind == "schema" for f in files):
            determined = _max_type(determined, "normal")
            risk = _max_risk(risk, "high")
            requires_approval = True
            reasons.append("包含数据库 schema 文件，升至 Normal / high 且必须人工审批")
            triggers.append("schema_files")
        if any(f.additions + f.deletions > data.line_upgrade_threshold for f in files):
            determined = _max_type(determined, "normal")
            risk = _max_risk(risk, "medium")
            reasons.append(
                f"存在单文件变更行数超过 {data.line_upgrade_threshold} 行，升至 Normal / medium"
            )
            triggers.append("line_threshold_exceeded")
        if any(f.file_kind == "other" for f in files):
            determined = _max_type(determined, "normal")
            reasons.append("包含非配置类文件（other），至少 Normal")
            triggers.append("other_files")

    critical_apps = [a for a in data.affected_apps if a.critical]
    if critical_apps:
        determined = _max_type(determined, "normal")
        risk = _max_risk(risk, "high")
        requires_approval = True
        names = ", ".join(a.name for a in critical_apps[:3])
        reasons.append(f"涉及核心链路业务应用（{names}），升至 Normal / high")
        triggers.append("core_app")

    # 高风险变更一律需人工审批（article：Normal 高风险需审批；与门禁规则一致）
    if risk == "high":
        requires_approval = True
        if "high_risk_requires_approval" not in triggers:
            triggers.append("high_risk_requires_approval")

    if data.declared_type == "emergency":
        if data.fix_kind == "bugfix" and data.has_active_p1_incident:
            determined = "emergency"
            requires_approval = False
            reasons.append(
                "声明 Emergency 且满足 bugfix + 活跃 P1+ 告警，判定 Emergency（事后补录）"
            )
            triggers.append("emergency_verified")
        else:
            determined = "normal"
            reasons.append(
                "声明 Emergency 不满足条件（需 bugfix 且受影响范围有活跃 P1+ 告警），降级 Normal"
            )
            triggers.append("emergency_downgraded")
    elif data.declared_type == "normal":
        if determined == "standard":
            determined = "normal"
            reasons.append("声明 Normal 不可降级，保持 Normal")
            triggers.append("declared_normal_floor")
    # 声明 standard 而自动结果更高时按自动结果（不允许人工降级）

    return GradingResult(
        determined_type=determined,
        risk_level=risk,
        requires_approval=requires_approval,
        reasons=reasons,
        triggers=triggers,
        threshold={"line_upgrade_threshold": data.line_upgrade_threshold},
    )
