"""初始化种子数据脚本。

用途：
- 插入预置角色和权限（如果 SQL schema.sql 已插入可跳过）
- 创建默认 admin 用户（密码需通过环境变量指定）

执行方式：
    BINGOPS_ADMIN_PASSWORD=your_password python -m bingops.scripts.init_data
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

# 加载 .env 文件到 os.environ
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from bingops.core.config import settings
from bingops.core.security import hash_password
from bingops.models.role import Permission, Role
from bingops.models.user import User
from bingops.models.user_role import RolePermission, UserRole

logger = logging.getLogger("bingops.scripts.init_data")

# ── 权限清单 ──────────────────────────────────────────────────────────────────

PERMISSIONS: list[tuple[str, str]] = [
    ("host:list", "查看主机列表"),
    ("host:get", "查看主机详情"),
    ("host:create", "创建主机"),
    ("host:update", "更新主机"),
    ("host:delete", "删除主机"),
    ("host_group:list", "查看主机组列表"),
    ("host_group:create", "创建主机组"),
    ("host_group:update", "更新主机组"),
    ("host_group:delete", "删除主机组"),
    ("deploy:list", "查看部署列表"),
    ("deploy:get", "查看部署详情"),
    ("deploy:execute", "执行部署"),
    ("deploy:cancel", "取消部署"),
    ("playbook:list", "查看 Playbook 列表"),
    ("playbook:create", "创建 Playbook"),
    ("playbook:update", "更新 Playbook"),
    ("playbook:delete", "删除 Playbook"),
    ("credential:list", "查看凭据列表"),
    ("credential:get", "查看凭据详情与引用反查"),
    ("credential:create", "创建凭据"),
    ("credential:update", "更新凭据"),
    ("credential:delete", "删除凭据"),
    ("gateway:list", "查看中转网关与主机可达性"),
    ("gateway:get", "查看中转网关详情"),
    ("gateway:create", "创建中转网关"),
    ("gateway:update", "更新中转网关"),
    ("gateway:delete", "删除中转网关"),
    ("task:list", "查看任务列表"),
    ("task:get", "查看任务详情"),
    ("task:create", "创建任务"),
    ("task:cancel", "取消任务"),
    ("user:list", "查看用户列表"),
    ("user:create", "创建用户"),
    ("user:update", "更新用户"),
    ("user:delete", "删除用户"),
    ("user:assign_role", "分配角色"),
    ("role:list", "查看角色列表"),
    ("role:create", "创建角色"),
    ("role:update", "更新角色"),
    ("role:delete", "删除角色"),
    ("audit:list", "查看审计日志"),
    ("audit:get", "查看审计详情"),
    ("tag:list", "查看标签列表"),
    ("tag:create", "创建标签"),
    ("tag:update", "更新标签"),
    ("tag:delete", "删除标签"),
    ("ticket:list", "查看工单"),
    ("ticket:create", "创建工单"),
    ("ticket:update", "更新工单"),
    ("ticket:assign", "指派工单"),
    ("ticket:delete", "删除工单"),
    ("ticket:approve", "审批工单"),
    ("ticket:attachment", "上传/删除工单附件"),
    ("change_freeze:list", "查看变更封禁窗口"),
    ("change_freeze:create", "创建变更封禁窗口"),
    ("change_freeze:delete", "删除变更封禁窗口"),
    ("change:list", "查看变更列表/详情/时间线/审批记录"),
    ("change:create", "创建变更/门禁预检"),
    ("change:update", "维护变更影响对象/申请解冻/插队"),
    ("change:cancel", "取消变更"),
    ("change:approve", "高风险变更审批"),
    ("change:unfreeze", "变更解冻特批审批"),
    ("change:priority_jump", "高优先级插队审批"),
    ("change:retro", "紧急变更事后补录审批"),
    ("change:operate", "重新裁决/灰度推进/手动操作"),
    ("change:manage", "变更管理操作（强制取消/关联执行等）"),
    ("change_slo:list", "查看变更 SLO 配置"),
    ("change_slo:create", "创建变更 SLO 配置"),
    ("change_slo:update", "更新变更 SLO 配置"),
    ("change_slo:delete", "删除变更 SLO 配置"),
    ("ticket_catalog:list", "查看服务目录"),
    ("ticket_catalog:create", "创建服务目录项"),
    ("ticket_catalog:update", "更新服务目录项"),
    ("ticket_catalog:delete", "删除服务目录项"),
    ("ticket_group:list", "查看处理组"),
    ("ticket_group:create", "创建处理组"),
    ("ticket_group:update", "更新处理组"),
    ("ticket_group:delete", "删除处理组"),
    ("oncall:list", "查看值班表"),
    ("oncall:create", "创建值班排班"),
    ("oncall:update", "更新值班排班"),
    ("oncall:delete", "删除值班排班"),
    ("runbook:list", "查看 Runbook 列表"),
    ("runbook:get", "查看 Runbook 详情"),
    ("runbook:create", "创建 Runbook"),
    ("runbook:update", "更新 Runbook"),
    ("runbook:delete", "删除 Runbook"),
    ("job:list", "查看任务执行列表"),
    ("job:get", "查看任务执行详情"),
    ("job:create", "创建并下发任务"),
    ("job:cancel", "取消任务"),
    # job:rollback 已于 v37 下线（平台不提供回滚），迁移里会 DELETE 旧权限行
    ("alert:list", "查看告警事件与规则映射"),
    ("alert:create", "创建告警规则映射"),
    ("alert:update", "更新告警规则映射"),
    ("alert:delete", "删除告警规则映射"),
    ("monitoring_source:list", "查看监控数据源"),
    ("monitoring_source:create", "创建监控数据源"),
    ("monitoring_source:update", "更新监控数据源"),
    ("monitoring_source:delete", "删除监控数据源"),
    ("notify_channel:list", "查看通知渠道"),
    ("notify_channel:create", "创建通知渠道"),
    ("notify_channel:update", "更新通知渠道"),
    ("notify_channel:delete", "删除通知渠道"),
    ("alert_mute:list", "查看告警屏蔽规则"),
    ("alert_mute:create", "创建告警屏蔽规则"),
    ("alert_mute:update", "更新告警屏蔽规则"),
    ("alert_mute:delete", "删除告警屏蔽规则"),
    ("alert:claim", "认领告警事件与标注处置结论"),
    # AI agent 编排层取数所需（与 CMDB 种子 SQL 中的码同名，按 code 幂等去重）
    ("cmdb_resource:list", "查看 CMDB 资源与关系"),
    ("cmdb_app:list", "查看业务应用与应用资源"),
]

ROLES: list[tuple[str, str, str, bool]] = [
    ("admin", "管理员", "超级管理员，拥有所有权限", True),
    ("operator", "运维操作员", "可执行部署、管理主机等操作", True),
    ("viewer", "只读查看", "只能查看资源，不能修改", True),
    ("auditor", "审计员", "可查看全部数据和审计日志", True),
    ("ai_agent", "AI Agent", "AI 编排层系统账号（只读取数 + 受控写）", False),
]

# ai_agent 角色权限码：巡检取数（sources 直连 REST）与告警数据面（E 组工具）所需最小集
AI_AGENT_PERMISSION_CODES = (
    "cmdb_resource:list", "cmdb_app:list", "ticket:list", "job:list",
    "alert:list", "alert_mute:list",
)


async def init_data() -> None:
    """初始化种子数据。"""
    engine = create_async_engine(settings.database_url, echo=False)
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as session:
        # 1. 插入权限
        for code, name in PERMISSIONS:
            result = await session.execute(select(Permission).where(Permission.code == code))
            if result.scalar_one_or_none() is None:
                session.add(Permission(code=code, name=name))
        await session.flush()
        logger.info("Permissions initialized: %d entries", len(PERMISSIONS))

        # 2. 插入角色
        for code, name, desc, is_system in ROLES:
            result = await session.execute(select(Role).where(Role.code == code))
            if result.scalar_one_or_none() is None:
                session.add(Role(code=code, name=name, description=desc, is_system=is_system))
        await session.flush()
        logger.info("Roles initialized: %d entries", len(ROLES))

        # 3-5. 角色权限分配（幂等：如已存在则跳过）
        from sqlalchemy import func
        rp_count_result = await session.execute(select(func.count()).select_from(RolePermission))
        rp_count = rp_count_result.scalar() or 0

        if rp_count > 0:
            logger.info("Role permissions already exist (%d entries), skipping", rp_count)
        else:
            all_perms_result = await session.execute(select(Permission))
            all_perms = list(all_perms_result.scalars().all())

            for code, filter_fn in [
                ("admin", lambda _: True),
                (
                    "operator",
                    lambda c: not c.startswith("user:")
                    and not c.startswith("role:")
                    and c not in ("change:unfreeze", "change:manage"),
                ),
                ("viewer", lambda c: c.endswith(":list") or c.endswith(":get")
                 or c == "ticket:create"),
                ("auditor", lambda c: c.endswith(":list") or c.endswith(":get")
                 or c.startswith("audit:")),
            ]:
                role_result = await session.execute(select(Role).where(Role.code == code))
                role = role_result.scalar_one()
                for perm in all_perms:
                    if filter_fn(perm.code):
                        session.add(RolePermission(role_id=role.id, permission_id=perm.id))

            await session.flush()
            logger.info("Role permissions assigned")

        # 5b. ai_agent 系统账号（角色权限 + 用户，独立幂等：不依赖全局 rp_count 跳过，
        #     已有部署重跑本脚本时新角色也能拿到权限）
        agent_role_result = await session.execute(select(Role).where(Role.code == "ai_agent"))
        agent_role = agent_role_result.scalar_one_or_none()
        if agent_role is not None:
            for perm_code in AI_AGENT_PERMISSION_CODES:
                perm_result = await session.execute(
                    select(Permission).where(Permission.code == perm_code)
                )
                perm = perm_result.scalar_one_or_none()
                if perm is None:
                    logger.warning("ai_agent permission missing, skip: %s", perm_code)
                    continue
                rp_result = await session.execute(
                    select(RolePermission).where(
                        RolePermission.role_id == agent_role.id,
                        RolePermission.permission_id == perm.id,
                    )
                )
                if rp_result.scalar_one_or_none() is None:
                    session.add(RolePermission(role_id=agent_role.id, permission_id=perm.id))
            await session.flush()
            logger.info("ai_agent role permissions ensured")

            agent_password = os.environ.get("BINGOPS_AGENT_PASSWORD", "")
            agent_user_result = await session.execute(
                select(User).where(User.username == "ai_agent")
            )
            if agent_user_result.scalar_one_or_none() is None:
                if not agent_password:
                    logger.warning(
                        "BINGOPS_AGENT_PASSWORD not set: ai_agent user creation skipped"
                    )
                else:
                    agent_user = User(
                        username="ai_agent",
                        email="ai_agent@bingops.local",
                        password_hash=hash_password(agent_password),
                        display_name="AI Agent",
                    )
                    session.add(agent_user)
                    await session.flush()
                    session.add(UserRole(user_id=agent_user.id, role_id=agent_role.id))
                    await session.flush()
                    logger.info("ai_agent user created (username: ai_agent)")
            else:
                logger.info("ai_agent user already exists, skipping")

        # 6. 创建默认 admin 用户
        admin_role_result = await session.execute(select(Role).where(Role.code == "admin"))
        admin_role = admin_role_result.scalar_one()
        admin_password = os.environ.get("BINGOPS_ADMIN_PASSWORD", "admin123456")
        result = await session.execute(select(User).where(User.username == "admin"))
        if result.scalar_one_or_none() is None:
            admin_user = User(
                username="admin",
                email="admin@bingops.local",
                password_hash=hash_password(admin_password),
                display_name="Administrator",
                is_superuser=True,
            )
            session.add(admin_user)
            await session.flush()
            session.add(UserRole(user_id=admin_user.id, role_id=admin_role.id))
            await session.flush()
            logger.info("Default admin user created (username: admin)")
        else:
            logger.info("Admin user already exists, skipping")

        await session.commit()
        logger.info("Seed data initialization completed")

    await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(init_data())
