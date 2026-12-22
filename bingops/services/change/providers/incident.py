"""IncidentProvider：查询受影响范围是否存在活跃 P1+ 告警（紧急变更系统判定）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.models.alert import AlertEvent
from bingops.models.cmdb.app_resource import CmdbAppResource


class AlertIncidentProvider:
    """基于平台 alert_events 的 P1+ 活跃告警查询。"""

    async def has_active_p1_incident(
        self,
        session: AsyncSession,
        *,
        app_ids: list[int],
        app_codes: list[str],
        resource_ids: list[int],
        now: datetime | None = None,
    ) -> bool:
        """存在 severity<=1（P1 及以上）的 firing 事件命中受影响范围即 True。"""
        if not app_ids and not app_codes and not resource_ids:
            return False

        wanted_resources = set(resource_ids)
        if app_ids:
            rows = await session.execute(
                select(CmdbAppResource.resource_id).where(
                    CmdbAppResource.app_id.in_(app_ids)
                )
            )
            wanted_resources.update(row[0] for row in rows.all())

        result = await session.execute(
            select(AlertEvent).where(
                AlertEvent.status == "firing",
                AlertEvent.severity <= 1,
            )
        )
        for event in result.scalars().all():
            event_rids = set(event.resource_ids or [])
            if event_rids & wanted_resources:
                return True
            labels = event.labels or {}
            if app_codes and (
                labels.get("app_code") in app_codes or labels.get("app") in app_codes
            ):
                return True
        return False


def get_incident_provider() -> AlertIncidentProvider:
    return AlertIncidentProvider()
