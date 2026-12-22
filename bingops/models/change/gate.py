"""门禁决策、审批任务与 SLO 配置 ORM 模型。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bingops.models.base import Base, BaseMixin


class ChangeGateDecision(Base):
    """门禁决策快照（不可变，仅 created_at）。"""

    __tablename__ = "change_gate_decisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    # initial | recheck | unfreeze | quota_release
    decision_type: Mapped[str] = mapped_column(String(32), nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    gray_scale: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    observe_secs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    require_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    budget_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    rules_triggered: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )


class ChangeApproval(BaseMixin, Base):
    """角色化单级审批任务（部分唯一索引：同一变更同类型仅一个 pending）。"""

    __tablename__ = "change_approvals"
    __table_args__ = (
        Index(
            "uq_change_approval_pending",
            "change_id",
            "approval_type",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("idx_change_approval_status", "status", "approval_type"),
        Index("idx_change_approval_change", "change_id"),
    )

    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    # high_risk | unfreeze | priority_jump | emergency_retro
    approval_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # change:approve | change:unfreeze | change:priority_jump | change:retro
    required_permission: Mapped[str] = mapped_column(String(64), nullable=False)
    # pending | approved | rejected | cancelled
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    requested_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    decided_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SloConfig(BaseMixin, Base):
    """业务应用 SLO 配置（启用态同一应用唯一，部分唯一索引保证）。"""

    __tablename__ = "slo_configs"
    __table_args__ = (
        Index(
            "uq_slo_config_enabled_app",
            "business_app_id",
            unique=True,
            postgresql_where=text("enabled = TRUE"),
        ),
    )

    business_app_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cmdb_business_apps.id", ondelete="CASCADE"), nullable=False,
    )
    target: Mapped[float] = mapped_column(Numeric(6, 5), nullable=False)
    window_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="calendar_month",
    )
    measurement: Mapped[str] = mapped_column(
        String(32), nullable=False, default="downtime_minutes",
    )
    query_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
