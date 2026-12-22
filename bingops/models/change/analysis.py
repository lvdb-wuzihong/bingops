"""AI 分析记录 ORM 模型（外部 Agent 回写，仅作建议）。"""

from __future__ import annotations

from sqlalchemy import BigInteger, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bingops.models.base import Base, BaseMixin


class ChangeAnalysis(BaseMixin, Base):
    """变更分析记录（impact_suggestion|risk_precheck|retro_related）。"""

    __tablename__ = "change_analyses"

    change_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("change_requests.id", ondelete="CASCADE"), nullable=False,
    )
    analysis_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # pending | succeeded | failed
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    result: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
