"""变更解冻配额放行后台任务（60s 周期，幂等、可重入）。"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bingops.services.change.quota_service import release_queued_changes

logger = logging.getLogger(f"bingops.{__name__}")

QUOTA_RELEASE_INTERVAL_SECONDS = 60


async def quota_release_loop(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """定时配额放行任务（多副本靠事务级 advisory lock 串行）。"""
    logger.info("Change quota release loop started")
    while True:
        try:
            async with session_factory() as session:
                await release_queued_changes(session)
        except Exception:
            logger.exception("Change quota release failed")
        await asyncio.sleep(QUOTA_RELEASE_INTERVAL_SECONDS)
