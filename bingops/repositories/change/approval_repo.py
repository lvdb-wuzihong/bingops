"""变更审批任务与 SLO/配额数据访问层。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.models.change.event import QuotaUsage
from bingops.models.change.gate import ChangeApproval, SloConfig
from bingops.models.change.request import ChangeRequest
from bingops.models.cmdb.business_app import CmdbBusinessApp


class ChangeApprovalRepo:
    """审批任务 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, approval: ChangeApproval) -> ChangeApproval:
        self._session.add(approval)
        await self._session.flush()
        return approval

    async def update(self, approval: ChangeApproval) -> ChangeApproval:
        await self._session.flush()
        return approval

    async def get_by_id(self, approval_id: int) -> ChangeApproval | None:
        result = await self._session.execute(
            select(ChangeApproval).where(ChangeApproval.id == approval_id)
        )
        return result.scalar_one_or_none()

    async def get_pending(self, change_id: int, approval_type: str) -> ChangeApproval | None:
        result = await self._session.execute(
            select(ChangeApproval).where(
                ChangeApproval.change_id == change_id,
                ChangeApproval.approval_type == approval_type,
                ChangeApproval.status == "pending",
            )
        )
        return result.scalar_one_or_none()

    async def list_pending_for_change(self, change_id: int) -> list[ChangeApproval]:
        result = await self._session.execute(
            select(ChangeApproval).where(
                ChangeApproval.change_id == change_id,
                ChangeApproval.status == "pending",
            )
        )
        return list(result.scalars().all())

    async def list_by_change(self, change_id: int) -> list[ChangeApproval]:
        result = await self._session.execute(
            select(ChangeApproval)
            .where(ChangeApproval.change_id == change_id)
            .order_by(ChangeApproval.created_at.asc(), ChangeApproval.id.asc())
        )
        return list(result.scalars().all())

    async def list_approvals(
        self,
        *,
        status: str | None = None,
        approval_type: str | None = None,
        change_id: int | None = None,
        required_permissions: list[str] | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[ChangeApproval, ChangeRequest]], int]:
        """分页查询审批任务（含关联变更摘要）。

        required_permissions 非空时只返回 required_permission 命中的任务
        （待审列表按用户权限过滤，或签）。
        """
        query = select(ChangeApproval, ChangeRequest).join(
            ChangeRequest, ChangeApproval.change_id == ChangeRequest.id,
        )
        count_query = select(func.count()).select_from(ChangeApproval)

        if status:
            query = query.where(ChangeApproval.status == status)
            count_query = count_query.where(ChangeApproval.status == status)
        if approval_type:
            query = query.where(ChangeApproval.approval_type == approval_type)
            count_query = count_query.where(ChangeApproval.approval_type == approval_type)
        if change_id is not None:
            query = query.where(ChangeApproval.change_id == change_id)
            count_query = count_query.where(ChangeApproval.change_id == change_id)
        if required_permissions is not None:
            if not required_permissions:
                return [], 0
            query = query.where(
                ChangeApproval.required_permission.in_(required_permissions)
            )
            count_query = count_query.where(
                ChangeApproval.required_permission.in_(required_permissions)
            )

        total = (await self._session.execute(count_query)).scalar() or 0
        query = (
            query.order_by(ChangeApproval.created_at.desc(), ChangeApproval.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        result = await self._session.execute(query)
        return [(row[0], row[1]) for row in result.all()], total


class SloConfigRepo:
    """SLO 配置 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, config: SloConfig) -> SloConfig:
        self._session.add(config)
        await self._session.flush()
        return config

    async def update(self, config: SloConfig) -> SloConfig:
        await self._session.flush()
        return config

    async def delete(self, config: SloConfig) -> None:
        await self._session.delete(config)
        await self._session.flush()

    async def get_by_id(self, slo_id: int) -> SloConfig | None:
        result = await self._session.execute(
            select(SloConfig).where(SloConfig.id == slo_id)
        )
        return result.scalar_one_or_none()

    async def get_enabled_by_app(self, business_app_id: int) -> SloConfig | None:
        result = await self._session.execute(
            select(SloConfig).where(
                SloConfig.business_app_id == business_app_id,
                SloConfig.enabled.is_(True),
            )
        )
        return result.scalar_one_or_none()

    async def list_enabled(
        self, business_app_id: int | None = None,
    ) -> list[SloConfig]:
        query = select(SloConfig).where(SloConfig.enabled.is_(True))
        if business_app_id is not None:
            query = query.where(SloConfig.business_app_id == business_app_id)
        result = await self._session.execute(query.order_by(SloConfig.id.asc()))
        return list(result.scalars().all())

    async def list_enabled_with_app(
        self, business_app_id: int | None = None,
    ) -> list[tuple[SloConfig, CmdbBusinessApp]]:
        query = (
            select(SloConfig, CmdbBusinessApp)
            .join(CmdbBusinessApp, SloConfig.business_app_id == CmdbBusinessApp.id)
            .where(SloConfig.enabled.is_(True))
        )
        if business_app_id is not None:
            query = query.where(SloConfig.business_app_id == business_app_id)
        result = await self._session.execute(query.order_by(SloConfig.id.asc()))
        return [(row[0], row[1]) for row in result.all()]


class QuotaUsageRepo:
    """配额使用 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def count_usage(self, quota_key: str, usage_date: date) -> int:
        result = await self._session.execute(
            select(func.count())
            .select_from(QuotaUsage)
            .where(
                QuotaUsage.quota_key == quota_key,
                QuotaUsage.usage_date == usage_date,
            )
        )
        return result.scalar() or 0

    async def create(self, usage: QuotaUsage) -> QuotaUsage:
        self._session.add(usage)
        await self._session.flush()
        return usage
