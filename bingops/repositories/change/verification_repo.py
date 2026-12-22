"""验证阶段与 AI 分析记录数据访问层。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.models.change.analysis import ChangeAnalysis
from bingops.models.change.verification import VerificationStage


class VerificationStageRepo:
    """验证阶段 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, stage: VerificationStage) -> VerificationStage:
        self._session.add(stage)
        await self._session.flush()
        return stage

    async def update(self, stage: VerificationStage) -> VerificationStage:
        await self._session.flush()
        return stage

    async def list_by_change(self, change_id: int) -> list[VerificationStage]:
        result = await self._session.execute(
            select(VerificationStage)
            .where(VerificationStage.change_id == change_id)
            .order_by(VerificationStage.id.asc())
        )
        return list(result.scalars().all())

    async def get_by_change_stage(
        self, change_id: int, stage: str,
    ) -> VerificationStage | None:
        result = await self._session.execute(
            select(VerificationStage).where(
                VerificationStage.change_id == change_id,
                VerificationStage.stage == stage,
            )
        )
        return result.scalar_one_or_none()


class ChangeAnalysisRepo:
    """AI 分析记录 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, analysis: ChangeAnalysis) -> ChangeAnalysis:
        self._session.add(analysis)
        await self._session.flush()
        return analysis

    async def list_by_change(self, change_id: int) -> list[ChangeAnalysis]:
        result = await self._session.execute(
            select(ChangeAnalysis)
            .where(ChangeAnalysis.change_id == change_id)
            .order_by(ChangeAnalysis.created_at.desc(), ChangeAnalysis.id.desc())
        )
        return list(result.scalars().all())
