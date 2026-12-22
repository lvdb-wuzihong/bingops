"""BingOps 运维平台 FastAPI 应用入口。

启动方式：
    uvicorn bingops.main:app --reload --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bingops.api import dependencies
from bingops.api.middleware.request_logging import RequestLoggingMiddleware
from bingops.api.v1 import (
    alerts,
    auth,
    credentials,
    feishu_events,
    gateways,
    jobs,
    roles,
    sd,
    tickets,
    users,
)
from bingops.api.v1.change import (
    agent_analyses,
    change_approvals,
    change_freezes,
    change_slos,
    changes,
    ci_callbacks,
)
from bingops.api.v1.cmdb import apps as cmdb_apps
from bingops.api.v1.cmdb import business_domains as cmdb_business_domains
from bingops.api.v1.cmdb import changes as cmdb_changes
from bingops.api.v1.cmdb import models as cmdb_models
from bingops.api.v1.cmdb import relationships as cmdb_relationships
from bingops.api.v1.cmdb import resources as cmdb_resources
from bingops.api.v1.cmdb import search as cmdb_search
from bingops.api.v1.cmdb import sync_tasks as cmdb_sync_tasks
from bingops.api.v1.cmdb import tags as cmdb_tags
from bingops.api.v1.ticket_meta import catalog_router, group_router, oncall_router
from bingops.core.config import settings
from bingops.core.exceptions import (
    AuthenticationError,
    BingOpsError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from bingops.core.logging import setup_logging
from bingops.services import alert_service
from bingops.tasks.change.quota_release import quota_release_loop

logger = logging.getLogger(__name__)

# 启动时统一配置日志（stdout 输出，供 K8S 采集）
setup_logging()

# ── 数据库引擎 ─────────────────────────────────────────────────────────────────
engine = create_async_engine(settings.database_url, echo=settings.debug, pool_size=10)
async_session_factory = async_sessionmaker(engine, expire_on_commit=False)


async def get_async_session() -> AsyncGenerator[AsyncSession]:
    """注入数据库会话。"""
    async with async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


# ── 应用生命周期 ───────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """启动/关闭钩子。"""
    # 启动时注入数据库会话依赖
    app.dependency_overrides[dependencies.get_db_session] = get_async_session

    # MCP 数据面：绑定会话工厂（工具不走 FastAPI DI，见 bingops/mcp/_shared.py）
    if settings.mcp_enabled:
        from bingops.mcp._shared import bind_session_factory
        bind_session_factory(async_session_factory)

    # 启动 Kafka 消费者（仅在 kafka_enabled=true 时）
    if settings.kafka_enabled:
        from bingops.tasks.cmdb.startup import start_cmdb_kafka_consumer
        await start_cmdb_kafka_consumer(async_session_factory)

    # 告警 stale 扫描（60s 周期，幂等 UPDATE，多副本无害；docs/monitoring-design.md §6）
    alert_sweep_task = asyncio.create_task(
        alert_service.alert_stale_sweep_loop(async_session_factory)
    )

    # 变更解冻配额放行（60s 周期，幂等、advisory lock 防多副本超发）
    change_quota_task = asyncio.create_task(
        quota_release_loop(async_session_factory)
    )

    # MCP streamable-http session manager 生命周期
    if settings.mcp_enabled:
        from bingops.mcp.server import mcp_lifespan
        async with mcp_lifespan():
            yield
    else:
        yield

    # 关闭时停止告警 stale 扫描
    alert_sweep_task.cancel()
    # 关闭时停止变更配额放行任务
    change_quota_task.cancel()

    # 关闭时停止 Kafka 消费者
    if settings.kafka_enabled:
        from bingops.tasks.cmdb.startup import stop_cmdb_kafka_consumer
        await stop_cmdb_kafka_consumer()

    # 关闭时释放连接池
    await engine.dispose()


# ── FastAPI 实例 ───────────────────────────────────────────────────────────────
app = FastAPI(
    title="BingOps",
    description="运维平台后端 API",
    version="0.1.0",
    lifespan=lifespan,
)

# 请求链路日志（request_id 分配 + 出入口记录 + 未捕获异常堆栈）
app.add_middleware(RequestLoggingMiddleware)

# CORS 跨域（默认放开全部；生产建议 BINGOPS_CORS_ORIGINS 收紧为指定源，逗号分隔）
_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    # JWT 走 Authorization 头而非 Cookie：credentials 模式与 "*" 通配不兼容，保持 False
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Swagger UI 中显示 Bearer Token 认证按钮
security = HTTPBearer(auto_error=False)


# ── 异常处理器 ─────────────────────────────────────────────────────────────────
@app.exception_handler(BingOpsError)
async def bingops_error_handler(request: Request, exc: BingOpsError) -> JSONResponse:
    status_map: dict[type[BingOpsError], int] = {
        ValidationError: 400,
        AuthenticationError: 401,
        PermissionDeniedError: 403,
        NotFoundError: 404,
        ConflictError: 409,
    }
    # 已显式映射的保留既有响应；其余（ExternalServiceError / InternalError 等）
    # 回落到异常自带 http_status，避免上游依赖故障（如 OSS/飞书 500）被误报成平台内部错误
    status_code = status_map.get(type(exc), exc.http_status)
    logger.warning(
        "Business exception handled",
        extra={
            "method": request.method,
            "path": request.url.path,
            "status_code": status_code,
            "error_message": exc.message,
        },
    )
    return JSONResponse(
        status_code=status_code,
        content={"code": status_code, "message": exc.message, "data": None},
    )


# ── 注册路由 ───────────────────────────────────────────────────────────────────
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(roles.router)
app.include_router(cmdb_models.router)
app.include_router(cmdb_resources.router)
app.include_router(cmdb_relationships.router)
app.include_router(cmdb_tags.router)
app.include_router(cmdb_apps.router)
app.include_router(cmdb_business_domains.router)
app.include_router(cmdb_changes.router)
app.include_router(cmdb_sync_tasks.router)
app.include_router(cmdb_search.router)
app.include_router(tickets.router)
app.include_router(catalog_router)
app.include_router(group_router)
app.include_router(oncall_router)
app.include_router(jobs.router)
app.include_router(credentials.router)
app.include_router(gateways.router)
app.include_router(alerts.router)
app.include_router(alerts.source_router)
app.include_router(alerts.channel_router)
app.include_router(feishu_events.router)
app.include_router(sd.router)
app.include_router(changes.router)
app.include_router(change_approvals.router)
app.include_router(change_slos.router)
app.include_router(change_freezes.router)
app.include_router(ci_callbacks.router)
app.include_router(agent_analyses.router)

# MCP 数据面（AI agent 工具，设计见 docs/ai-agent-mcp-design.md）
if settings.mcp_enabled:
    from bingops.mcp.server import mount_mcp
    mount_mcp(app)


# ── 健康检查 ───────────────────────────────────────────────────────────────────
@app.get("/api/health", tags=["system"])
async def health_check() -> dict:
    return {"code": 0, "message": "ok", "data": {"status": "healthy"}}
