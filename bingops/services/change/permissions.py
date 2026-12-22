"""变更模块权限判定辅助（角色权限码校验）。"""

from __future__ import annotations

from bingops.models.user import User


def user_permission_codes(user: User) -> set[str]:
    """返回用户拥有的全部权限码（超管不展开，调用方用 is_superuser 判定）。"""
    return {perm.code for role in user.roles for perm in role.permissions}


def user_has_permission(user: User, permission: str) -> bool:
    """判断用户是否拥有指定权限码（超管恒真）。"""
    if user.is_superuser:
        return True
    return permission in user_permission_codes(user)
