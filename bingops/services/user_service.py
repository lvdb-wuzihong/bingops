"""用户管理服务。"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.exceptions import ConflictError, NotFoundError
from bingops.core.security import hash_password
from bingops.models.jobs import JobExecution
from bingops.models.ticket import Ticket, TicketApproval, TicketAttachment, TicketComment
from bingops.models.user import User
from bingops.repositories.role_repo import RoleRepo
from bingops.repositories.user_repo import UserRepo
from bingops.schemas.user import UserCreate, UserUpdate

logger = logging.getLogger(f"bingops.{__name__}")


async def list_users(
    session: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 20,
    keyword: str | None = None,
) -> tuple[list[User], int]:
    """分页查询用户列表。"""
    repo = UserRepo(session)
    return await repo.list_users(page=page, page_size=page_size, keyword=keyword)


async def get_user(session: AsyncSession, user_id: int) -> User:
    """获取用户详情。"""
    repo = UserRepo(session)
    user = await repo.get_by_id(user_id)
    if user is None:
        raise NotFoundError("User", user_id)
    return user


async def create_user(session: AsyncSession, payload: UserCreate) -> User:
    """创建用户。"""
    repo = UserRepo(session)

    if await repo.get_by_username(payload.username):
        raise ConflictError("User", f"username '{payload.username}' already exists")
    if await repo.get_by_email(payload.email):
        raise ConflictError("User", f"email '{payload.email}' already exists")

    user = User(
        username=payload.username,
        email=payload.email,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        is_superuser=payload.is_superuser,
    )
    user = await repo.create(user)
    await session.commit()

    logger.info("User created", extra={"user_id": user.id, "username": user.username})
    return user


async def update_user(session: AsyncSession, user_id: int, payload: UserUpdate) -> User:
    """更新用户信息。"""
    repo = UserRepo(session)
    user = await repo.get_by_id(user_id)
    if user is None:
        raise NotFoundError("User", user_id)

    update_data = payload.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(user, field, value)

    user = await repo.update(user)
    await session.commit()

    logger.info("User updated", extra={"user_id": user_id})
    return user


async def _find_user_references(session: AsyncSession, user_id: int) -> list[str]:
    """返回引用该用户的业务表（存在任一记录即不可物理删除）。"""
    checks = [
        ("工单（创建人）", select(Ticket.id).where(Ticket.creator_id == user_id).limit(1)),
        ("工单（处理人）", select(Ticket.id).where(Ticket.assignee_id == user_id).limit(1)),
        ("工单评论", select(TicketComment.id).where(TicketComment.user_id == user_id).limit(1)),
        (
            "工单审批",
            select(TicketApproval.id).where(TicketApproval.approver_id == user_id).limit(1),
        ),
        (
            "工单附件",
            select(TicketAttachment.id).where(TicketAttachment.uploaded_by == user_id).limit(1),
        ),
        ("任务执行", select(JobExecution.id).where(JobExecution.triggered_by == user_id).limit(1)),
    ]
    references: list[str] = []
    for label, stmt in checks:
        if (await session.execute(stmt)).scalar_one_or_none() is not None:
            references.append(label)
    return references


async def delete_user(session: AsyncSession, user_id: int) -> None:
    """删除用户；存在业务记录引用时拒绝（409），应改为禁用。

    工单/审批/评论/附件/任务执行均以 NOT NULL 外键引用 users，
    物理删除会破坏审计链且被数据库拒绝；有历史记录的用户应设置 is_active=false。
    """
    repo = UserRepo(session)
    user = await repo.get_by_id(user_id)
    if user is None:
        raise NotFoundError("User", user_id)

    references = await _find_user_references(session, user_id)
    if references:
        raise ConflictError(
            "User",
            f"user is referenced by {', '.join(references)}; "
            "disable the account (is_active=false) instead of deleting",
        )

    try:
        await repo.delete(user_id)
        await session.commit()
    except IntegrityError:
        # 兜底：新增表若未纳入引用检查，转 409 而非 500
        await session.rollback()
        raise ConflictError(
            "User",
            "user is referenced by business records; "
            "disable the account (is_active=false) instead of deleting",
        )

    logger.info("User deleted", extra={"user_id": user_id})


async def assign_roles(session: AsyncSession, user_id: int, role_codes: list[str]) -> User:
    """为用户分配角色（全量替换）。"""
    user_repo = UserRepo(session)
    role_repo = RoleRepo(session)

    user = await user_repo.get_by_id(user_id)
    if user is None:
        raise NotFoundError("User", user_id)

    role_ids: list[str] = []
    for code in role_codes:
        role = await role_repo.get_by_code(code)
        if role is None:
            raise NotFoundError("Role", code)
        role_ids.append(role.id)

    await user_repo.replace_roles(user_id, role_ids)
    await session.commit()

    # 重新加载用户数据
    user = await user_repo.get_by_id(user_id)
    logger.info("User roles assigned", extra={"user_id": user_id, "roles": role_codes})
    return user  # type: ignore[return-value]
