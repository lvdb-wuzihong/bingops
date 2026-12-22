"""BudgetProvider：错误预算输入提供方（Phase 1 Mock，Phase 3 Prometheus）。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.config import settings
from bingops.services.change.budget import AppBudgetInput

logger = logging.getLogger(f"bingops.{__name__}")


class BudgetProviderError(RuntimeError):
    """预算 Provider 不可用/未实现（门禁层捕获后降级人工审批）。"""


def _parse_datetime(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            logger.warning("Invalid last_incident_at in mock budget config")
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


class MockBudgetProvider:
    """按 BINGOPS_CHANGE_MOCK_BUDGET_JSON 返回预算输入（测试/演示用）。"""

    async def get_status(
        self, session: AsyncSession, app_ids: list[int], now: datetime,
    ) -> dict[int, AppBudgetInput]:
        raw = (settings.change_mock_budget_json or "").strip()
        configured: dict = {}
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    configured = parsed
            except json.JSONDecodeError:
                logger.warning("Invalid BINGOPS_CHANGE_MOCK_BUDGET_JSON, using defaults")

        result: dict[int, AppBudgetInput] = {}
        for app_id in app_ids:
            item = configured.get(str(app_id), configured.get(app_id, {}))
            if not isinstance(item, dict):
                item = {}
            try:
                consumed = float(item.get("consumed_downtime_minutes", 0) or 0)
            except (TypeError, ValueError):
                consumed = 0.0
            try:
                consecutive = int(item.get("consecutive_failed_changes", 0) or 0)
            except (TypeError, ValueError):
                consecutive = 0
            result[app_id] = AppBudgetInput(
                business_app_id=app_id,
                consumed_downtime_minutes=max(0.0, consumed),
                last_incident_at=_parse_datetime(item.get("last_incident_at")),
                consecutive_failed_changes=max(0, consecutive),
            )
        return result


class PrometheusBudgetProvider:
    """Phase 3 占位：未实现时抛出 ProviderError，门禁降级人工审批（fail-open）。"""

    async def get_status(
        self, session: AsyncSession, app_ids: list[int], now: datetime,
    ) -> dict[int, AppBudgetInput]:
        raise BudgetProviderError(
            "prometheus budget provider is not implemented (Phase 3); "
            "fall back to manual approval"
        )


def get_budget_provider() -> MockBudgetProvider | PrometheusBudgetProvider:
    """按配置返回预算 Provider（默认 mock）。"""
    if settings.change_budget_provider == "prometheus":
        return PrometheusBudgetProvider()
    return MockBudgetProvider()
