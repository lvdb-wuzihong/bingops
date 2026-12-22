"""外部 CI/CD 变更执行记录与事件 ORM 模型。

设计：变更模块不绑定 runner/job_executions，发布执行由外部 CI/CD 流水线承载，
通过 X-CI-Token 回调登记 execution 与灰度/结果进度。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bingops.models.base import Base, BaseMixin


class ChangeExecution(BaseMixin, Base):
    """变更执行记录（provider 无关：外部 CI/CD 流水线/人工执行登记）。"""

    __tablename__ = "change_executions"
    __table_args__ = (
        Index("idx_change_execution_change", "change_id"),
        Index("idx_change_execution_external_ref", "external_ref"),
    )

    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    # jenkins | gitlab_ci | github_actions | argocd | manual | other
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    # 发布模式：full=全量发布（当前 Jenkins/helm，默认） | gray=灰度（能力保留，待未来执行器）
    rollout_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="full")
    # 外部流水线/任务标识（唯一性由服务层按 provider+external_ref 校验）
    external_ref: Mapped[str] = mapped_column(String(256), nullable=False)
    external_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # running | observing | succeeded | failed | rolled_back | cancelled
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    gray_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChangeExecutionEvent(Base):
    """执行阶段/结果上报事件（不可变，仅 created_at）。"""

    __tablename__ = "change_execution_events"
    __table_args__ = (
        Index("idx_change_execution_event_exec", "execution_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    execution_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_executions.id", ondelete="CASCADE"), nullable=False,
    )
    # running | observing | succeeded | failed | rolled_back | cancelled
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    gray_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
