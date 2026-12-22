"""变更封禁窗口 schema（与工单兼容 schema 复用）。"""

from bingops.schemas.ticket import FreezeCreate, FreezeResponse

__all__ = ["FreezeCreate", "FreezeResponse"]
