"""变更单主表、文件、影响对象、门禁决策、事件与关联表数据访问层。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.models.change.event import ChangeEvent
from bingops.models.change.execution import ChangeExecution, ChangeExecutionEvent
from bingops.models.change.gate import ChangeGateDecision
from bingops.models.change.request import (
    ChangeFile,
    ChangeImpactTarget,
    ChangeRequest,
    ChangeTicketLink,
)


class ChangeRequestRepo:
    """变更单 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, change: ChangeRequest) -> ChangeRequest:
        self._session.add(change)
        await self._session.flush()
        return change

    async def update(self, change: ChangeRequest) -> ChangeRequest:
        await self._session.flush()
        return change

    async def get_by_id(self, change_id: int) -> ChangeRequest | None:
        result = await self._session.execute(
            select(ChangeRequest).where(ChangeRequest.id == change_id)
        )
        return result.scalar_one_or_none()

    async def get_for_update(self, change_id: int) -> ChangeRequest | None:
        """行锁读取（审批/下发/取消/配额放行并发控制）。"""
        result = await self._session.execute(
            select(ChangeRequest)
            .where(ChangeRequest.id == change_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def list_changes(
        self,
        *,
        status: str | None = None,
        determined_type: str | None = None,
        risk_level: str | None = None,
        business_app_id: int | None = None,
        creator_id: int | None = None,
        keyword: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[ChangeRequest], int]:
        """多条件分页查询（按 created_at 倒序）。"""
        query = select(ChangeRequest)
        count_query = select(func.count()).select_from(ChangeRequest)

        def _apply(cond) -> None:
            nonlocal query, count_query
            query = query.where(cond)
            count_query = count_query.where(cond)

        if status:
            _apply(ChangeRequest.status == status)
        if determined_type:
            _apply(ChangeRequest.determined_type == determined_type)
        if risk_level:
            _apply(ChangeRequest.risk_level == risk_level)
        if creator_id is not None:
            _apply(ChangeRequest.creator_id == creator_id)
        if business_app_id is not None:
            _apply(
                ChangeRequest.id.in_(
                    select(ChangeImpactTarget.change_id).where(
                        ChangeImpactTarget.target_type == "business_app",
                        ChangeImpactTarget.target_id == business_app_id,
                    )
                )
            )
        if keyword:
            like = f"%{keyword}%"
            _apply(or_(ChangeRequest.title.ilike(like), ChangeRequest.change_no.ilike(like)))
        if created_from is not None:
            _apply(ChangeRequest.created_at >= created_from)
        if created_to is not None:
            _apply(ChangeRequest.created_at < created_to)

        total = (await self._session.execute(count_query)).scalar() or 0
        query = (
            query.order_by(ChangeRequest.created_at.desc(), ChangeRequest.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        result = await self._session.execute(query)
        return list(result.scalars().all()), total

    async def list_queued_for_update(self) -> list[ChangeRequest]:
        """配额队列（FIFO，按创建时间升序，行锁防多副本重复放行）。"""
        result = await self._session.execute(
            select(ChangeRequest)
            .where(ChangeRequest.status == "queued")
            .order_by(ChangeRequest.created_at.asc(), ChangeRequest.id.asc())
            .with_for_update()
        )
        return list(result.scalars().all())


class ChangeFileRepo:
    """变更文件明细 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, file: ChangeFile) -> ChangeFile:
        self._session.add(file)
        await self._session.flush()
        return file

    async def delete_by_change(self, change_id: int) -> int:
        """删除变更单下所有文件明细（用于 diff 重新同步替换）。"""
        from sqlalchemy import delete

        result = await self._session.execute(
            delete(ChangeFile).where(ChangeFile.change_id == change_id)
        )
        await self._session.flush()
        return result.rowcount or 0

    async def list_by_change(self, change_id: int) -> list[ChangeFile]:
        result = await self._session.execute(
            select(ChangeFile)
            .where(ChangeFile.change_id == change_id)
            .order_by(ChangeFile.id.asc())
        )
        return list(result.scalars().all())


class ChangeImpactTargetRepo:
    """影响对象 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, target: ChangeImpactTarget) -> ChangeImpactTarget:
        self._session.add(target)
        await self._session.flush()
        return target

    async def update(self, target: ChangeImpactTarget) -> ChangeImpactTarget:
        await self._session.flush()
        return target

    async def list_by_change(self, change_id: int) -> list[ChangeImpactTarget]:
        result = await self._session.execute(
            select(ChangeImpactTarget)
            .where(ChangeImpactTarget.change_id == change_id)
            .order_by(ChangeImpactTarget.id.asc())
        )
        return list(result.scalars().all())

    async def list_confirmed(self, change_id: int) -> list[ChangeImpactTarget]:
        result = await self._session.execute(
            select(ChangeImpactTarget).where(
                ChangeImpactTarget.change_id == change_id,
                ChangeImpactTarget.status == "confirmed",
            )
        )
        return list(result.scalars().all())

    async def get_by_id(self, target_id: int) -> ChangeImpactTarget | None:
        result = await self._session.execute(
            select(ChangeImpactTarget).where(ChangeImpactTarget.id == target_id)
        )
        return result.scalar_one_or_none()

    async def get_by_unique(
        self, change_id: int, target_type: str, target_uid: int,
    ) -> ChangeImpactTarget | None:
        result = await self._session.execute(
            select(ChangeImpactTarget).where(
                ChangeImpactTarget.change_id == change_id,
                ChangeImpactTarget.target_type == target_type,
                ChangeImpactTarget.target_id == target_uid,
            )
        )
        return result.scalar_one_or_none()


class ChangeGateDecisionRepo:
    """门禁决策快照 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, decision: ChangeGateDecision) -> ChangeGateDecision:
        self._session.add(decision)
        await self._session.flush()
        return decision

    async def get_latest_by_change(self, change_id: int) -> ChangeGateDecision | None:
        result = await self._session.execute(
            select(ChangeGateDecision)
            .where(ChangeGateDecision.change_id == change_id)
            .order_by(ChangeGateDecision.created_at.desc(), ChangeGateDecision.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()


class ChangeEventRepo:
    """事件时间线 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        change_id: int,
        *,
        actor_type: str,
        action: str,
        actor_id: int | None = None,
        from_status: str | None = None,
        to_status: str | None = None,
        payload: dict | None = None,
    ) -> ChangeEvent:
        event = ChangeEvent(
            change_id=change_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            from_status=from_status,
            to_status=to_status,
            payload=payload or {},
        )
        self._session.add(event)
        await self._session.flush()
        return event

    async def list_by_change(self, change_id: int) -> list[ChangeEvent]:
        result = await self._session.execute(
            select(ChangeEvent)
            .where(ChangeEvent.change_id == change_id)
            .order_by(ChangeEvent.created_at.asc(), ChangeEvent.id.asc())
        )
        return list(result.scalars().all())


class ChangeTicketLinkRepo:
    """变更↔工单关联 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, link: ChangeTicketLink) -> ChangeTicketLink:
        self._session.add(link)
        await self._session.flush()
        return link

    async def list_by_change(self, change_id: int) -> list[ChangeTicketLink]:
        result = await self._session.execute(
            select(ChangeTicketLink)
            .where(ChangeTicketLink.change_id == change_id)
            .order_by(ChangeTicketLink.id.asc())
        )
        return list(result.scalars().all())


class ChangeExecutionRepo:
    """外部 CI/CD 执行记录 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, execution: ChangeExecution) -> ChangeExecution:
        self._session.add(execution)
        await self._session.flush()
        return execution

    async def update(self, execution: ChangeExecution) -> ChangeExecution:
        await self._session.flush()
        return execution

    async def get_by_id(self, execution_id: int) -> ChangeExecution | None:
        result = await self._session.execute(
            select(ChangeExecution).where(ChangeExecution.id == execution_id)
        )
        return result.scalar_one_or_none()

    async def get_active_by_change(self, change_id: int) -> ChangeExecution | None:
        result = await self._session.execute(
            select(ChangeExecution).where(
                ChangeExecution.change_id == change_id,
                ChangeExecution.status.in_(("running", "observing")),
            )
        )
        return result.scalar_one_or_none()

    async def get_by_external_ref(
        self, change_id: int, provider: str, external_ref: str,
    ) -> ChangeExecution | None:
        result = await self._session.execute(
            select(ChangeExecution).where(
                ChangeExecution.change_id == change_id,
                ChangeExecution.provider == provider,
                ChangeExecution.external_ref == external_ref,
            )
        )
        return result.scalar_one_or_none()

    async def list_by_change(self, change_id: int) -> list[ChangeExecution]:
        result = await self._session.execute(
            select(ChangeExecution)
            .where(ChangeExecution.change_id == change_id)
            .order_by(ChangeExecution.id.asc())
        )
        return list(result.scalars().all())


class ChangeExecutionEventRepo:
    """执行阶段/结果上报事件 Repository。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, event: ChangeExecutionEvent) -> ChangeExecutionEvent:
        self._session.add(event)
        await self._session.flush()
        return event

    async def list_by_execution(self, execution_id: int) -> list[ChangeExecutionEvent]:
        result = await self._session.execute(
            select(ChangeExecutionEvent)
            .where(ChangeExecutionEvent.execution_id == execution_id)
            .order_by(ChangeExecutionEvent.created_at.asc(), ChangeExecutionEvent.id.asc())
        )
        return list(result.scalars().all())

