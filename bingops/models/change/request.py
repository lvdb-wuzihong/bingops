"""变更单主表、文件明细、影响对象与关联表 ORM 模型。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bingops.models.base import Base, BaseMixin


class ChangeRequest(BaseMixin, Base):
    """变更单主表（CHG-{id:08d}，全生命周期单一状态源）。"""

    __tablename__ = "change_requests"

    change_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 来源：api | ci
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="api")
    # 提交人声明：standard | normal | emergency
    declared_type: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    # 系统判定级别（自动分级结果，不可人工降级）
    determined_type: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    # 修复类型：bugfix | feature | other
    fix_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="other")
    emergency_justification: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 风险等级：low | medium | high（只升不降）
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="low")
    creator_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=False,
    )
    rollback_cmd: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 主应用（新建轻量录入时指定；影响对象解析 / 当前版本读取的起点）
    primary_business_app_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 目标版本（新 TAG）与基线版本（旧 TAG，创建时可从 CMDB 当前版本自动带出）
    code_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    previous_code_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    external_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    repo_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    gray_scale: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    observe_secs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    high_priority: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 状态（矩阵见 docs/change-management-design.md §5）
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="created")
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    grading_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChangeFile(Base):
    """文件变更明细（不可变，仅 created_at）。"""

    __tablename__ = "change_files"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    # config | code | schema | other
    file_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    additions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deletions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )


class ChangeImpactTarget(BaseMixin, Base):
    """变更影响对象（区分来源与确认状态；门禁只读 confirmed）。"""

    __tablename__ = "change_impact_targets"
    __table_args__ = (
        UniqueConstraint(
            "change_id", "target_type", "target_id", name="uq_change_impact_target",
        ),
    )

    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    # business_app | resource
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # ci | user | rule | cmdb_topology | ai_agent
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    # confirmed | suggested | rejected
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="suggested")
    # high | medium | low（AI/拓扑来源使用，可空）
    confidence: Mapped[str | None] = mapped_column(String(8), nullable=True)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    confirmed_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChangeTicketLink(Base):
    """变更↔工单关联（不可变，仅 created_at）。"""

    __tablename__ = "change_ticket_links"
    __table_args__ = (
        UniqueConstraint(
            "change_id", "ticket_id", "relation_type", name="uq_change_ticket_link",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    ticket_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False,
    )
    # incident | ops_request | rollback | related
    relation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
