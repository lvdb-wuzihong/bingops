"""兼容层：封禁窗口服务已迁至 bingops.services.change.freeze_service。

旧引用（工单旧路由等）继续经本模块转发；新代码请直接依赖
 `bingops.services.change.freeze_service`。
"""

from bingops.services.change.freeze_service import (
    _freeze_hits_models,
    create_freeze,
    delete_freeze,
    find_active_freezes_for_models,
    list_freezes,
)

__all__ = [
    "list_freezes",
    "create_freeze",
    "delete_freeze",
    "find_active_freezes_for_models",
    "_freeze_hits_models",
]
