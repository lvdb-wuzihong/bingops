"""SLO 配置 schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from bingops.models.change.gate import SloConfig


class SloConfigCreate(BaseModel):
    """新建 SLO 配置请求。"""

    business_app_id: int = Field(description="对应 CMDB 业务应用 ID")
    target: float = Field(gt=0, lt=1, description="SLO 目标，如 0.999")
    window_type: Literal["calendar_month", "rolling_30d"] = "calendar_month"
    measurement: Literal["downtime_minutes"] = "downtime_minutes"
    query_config: dict = Field(default_factory=dict, description="未来指标源查询配置")
    enabled: bool = True


class SloConfigUpdate(BaseModel):
    """更新 SLO 配置请求。"""

    target: float | None = Field(default=None, gt=0, lt=1)
    window_type: Literal["calendar_month", "rolling_30d"] | None = None
    measurement: Literal["downtime_minutes"] | None = None
    query_config: dict | None = None
    enabled: bool | None = None


class SloConfigResponse(BaseModel):
    """SLO 配置响应。"""

    id: int
    business_app_id: int
    business_app_name: str | None = None
    app_code: str | None = None
    target: float
    window_type: str
    measurement: str
    query_config: dict
    enabled: bool
    created_at: datetime
    updated_at: datetime


def slo_to_response(
    config: SloConfig, app_name: str | None = None, app_code: str | None = None,
) -> dict:
    """ORM SLO 配置转响应字典。"""
    return SloConfigResponse(
        id=config.id,
        business_app_id=config.business_app_id,
        business_app_name=app_name,
        app_code=app_code,
        target=float(config.target),
        window_type=config.window_type,
        measurement=config.measurement,
        query_config=config.query_config or {},
        enabled=config.enabled,
        created_at=config.created_at,
        updated_at=config.updated_at,
    ).model_dump(mode="json")


class BudgetStatusResponse(BaseModel):
    """单业务应用当前错误预算状态（/changes/budgets 响应项）。"""

    business_app_id: int
    business_app_name: str | None = None
    app_code: str | None = None
    has_slo: bool
    status: str  # sufficient|conservative|exhausted|no_slo
    target: float | None = None
    window_type: str | None = None
    window_minutes: float | None = None
    allowed_downtime_minutes: float | None = None
    consumed_downtime_minutes: float | None = None
    remaining_ratio: float
    remaining_percent: float
    last_incident_at: datetime | None = None
    consecutive_failed_changes: int = 0
