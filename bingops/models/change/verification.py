"""CI 验证阶段 ORM 模型。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bingops.models.base import Base, BaseMixin


class VerificationStage(BaseMixin, Base):
    """验证阶段（static_analysis|unit_test|integration_test|security_scan）。"""

    __tablename__ = "verification_stages"
    __table_args__ = (
        UniqueConstraint("change_id", "stage", name="uq_verification_stage"),
    )

    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    # pending | running | passed | failed | skipped
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    report_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
