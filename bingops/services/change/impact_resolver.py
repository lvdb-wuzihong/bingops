"""确定性影响对象解析（docs/change-management-design.md §9.1，Phase 1b 基础版）。

权威来源：显式传入的业务应用/资源 + repo_url 规范化匹配 + 资源归属应用映射；
拓扑展开（suggested）留待 Phase 3 扩展。门禁/分级/预算只读 confirmed 目标。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.exceptions import NotFoundError, ValidationError
from bingops.models.change.request import ChangeImpactTarget, ChangeRequest
from bingops.models.cmdb.app_resource import CmdbAppResource
from bingops.models.cmdb.business_app import CmdbBusinessApp
from bingops.models.cmdb.resource import CmdbResource
from bingops.repositories.change.request_repo import ChangeImpactTargetRepo
from bingops.services.change.grading import AffectedApp

logger = logging.getLogger(f"bingops.{__name__}")


def normalize_repo_url(url: str | None) -> str:
    """规范化仓库地址（去协议/末尾斜杠/.git，统一小写）用于规则匹配。"""
    value = (url or "").strip().lower()
    if not value:
        return ""
    for prefix in ("https://", "http://", "ssh://", "git://"):
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    if value.startswith("git@"):
        value = value[4:]
        if ":" in value:
            host, path = value.split(":", 1)
            value = f"{host}/{path}"
    value = value.rstrip("/")
    if value.endswith(".git"):
        value = value[:-4]
    return value.rstrip("/")


def _is_critical_app(app: CmdbBusinessApp) -> bool:
    labels = app.labels or {}
    raw = labels.get("critical")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() == "true"
    return False


async def _get_or_create_target(
    session: AsyncSession,
    *,
    change_id: int,
    target_type: str,
    target_id: int,
    source: str,
    status: str,
    confidence: str | None = None,
    evidence: dict | None = None,
) -> ChangeImpactTarget:
    repo = ChangeImpactTargetRepo(session)
    existing = await repo.get_by_unique(change_id, target_type, target_id)
    if existing is not None:
        # 已确认/已拒绝不覆盖；suggested 被确定性规则确认时升级
        if existing.status == "suggested" and status == "confirmed":
            existing.status = "confirmed"
            existing.source = source
            existing.confidence = confidence
            existing.evidence = {**(existing.evidence or {}), **(evidence or {})}
            await repo.update(existing)
        return existing
    target = ChangeImpactTarget(
        change_id=change_id,
        target_type=target_type,
        target_id=target_id,
        source=source,
        status=status,
        confidence=confidence,
        evidence=evidence or {},
    )
    return await repo.create(target)


async def resolve_and_store(
    session: AsyncSession,
    change: ChangeRequest,
    *,
    repo_url: str | None = None,
    business_app_ids: list[int] | None = None,
    resource_ids: list[int] | None = None,
) -> list[ChangeImpactTarget]:
    """解析并写入影响对象，返回本次新增/更新的目标列表。"""
    source = "ci" if change.source == "ci" else "user"
    touched: list[ChangeImpactTarget] = []

    app_ids = list(dict.fromkeys(business_app_ids or []))
    if app_ids:
        rows = await session.execute(
            select(CmdbBusinessApp).where(CmdbBusinessApp.id.in_(app_ids))
        )
        found_apps = {app.id: app for app in rows.scalars().all()}
        missing_apps = [aid for aid in app_ids if aid not in found_apps]
        if missing_apps:
            raise NotFoundError("CmdbBusinessApp", str(missing_apps))
        for app_id in app_ids:
            target = await _get_or_create_target(
                session,
                change_id=change.id,
                target_type="business_app",
                target_id=app_id,
                source=source,
                status="confirmed",
                evidence={"kind": "explicit"},
            )
            touched.append(target)

    res_ids = list(dict.fromkeys(resource_ids or []))
    if res_ids:
        rows = await session.execute(
            select(CmdbResource).where(
                CmdbResource.id.in_(res_ids),
                CmdbResource.deleted_at.is_(None),
            )
        )
        found_res = {res.id for res in rows.scalars().all()}
        missing_res = [rid for rid in res_ids if rid not in found_res]
        if missing_res:
            raise NotFoundError("CmdbResource", str(missing_res))
        for rid in res_ids:
            target = await _get_or_create_target(
                session,
                change_id=change.id,
                target_type="resource",
                target_id=rid,
                source=source,
                status="confirmed",
                evidence={"kind": "explicit"},
            )
            touched.append(target)

        # 规则：目标资源已归属业务应用（cmdb_app_resources）→ 应用影响对象（confirmed）
        link_rows = await session.execute(
            select(CmdbAppResource.app_id, CmdbAppResource.resource_id).where(
                CmdbAppResource.resource_id.in_(res_ids)
            )
        )
        app_to_rids: dict[int, list[int]] = {}
        for app_id, rid in link_rows.all():
            app_to_rids.setdefault(app_id, []).append(rid)
        for app_id, linked_rids in app_to_rids.items():
            target = await _get_or_create_target(
                session,
                change_id=change.id,
                target_type="business_app",
                target_id=app_id,
                source="rule",
                status="confirmed",
                evidence={"kind": "resource_app_link", "resource_ids": sorted(linked_rids)},
            )
            touched.append(target)

    # 规则：repo_url 规范化匹配 cmdb_business_apps.repo_url → 业务应用（confirmed）
    normalized = normalize_repo_url(repo_url)
    if normalized:
        rows = await session.execute(
            select(CmdbBusinessApp).where(
                CmdbBusinessApp.repo_url.is_not(None),
                CmdbBusinessApp.repo_url != "",
            )
        )
        for app in rows.scalars().all():
            if normalize_repo_url(app.repo_url) == normalized:
                target = await _get_or_create_target(
                    session,
                    change_id=change.id,
                    target_type="business_app",
                    target_id=app.id,
                    source="rule",
                    status="confirmed",
                    evidence={"kind": "repo_url", "repo_url": repo_url},
                )
                touched.append(target)

    # 规则：CMDB 应用 dependencies 声明 → 一跳依赖应用（suggested，人工确认，不递归）
    confirmed_rows = await session.execute(
        select(ChangeImpactTarget.target_id).where(
            ChangeImpactTarget.change_id == change.id,
            ChangeImpactTarget.target_type == "business_app",
            ChangeImpactTarget.status == "confirmed",
        )
    )
    confirmed_app_ids = sorted({row[0] for row in confirmed_rows.all()})
    if confirmed_app_ids:
        app_rows = await session.execute(
            select(CmdbBusinessApp).where(CmdbBusinessApp.id.in_(confirmed_app_ids))
        )
        source_apps = list(app_rows.scalars().all())
        dep_codes = {
            str(dep.get("app_code") or dep.get("code"))
            for app in source_apps
            for dep in (app.dependencies or [])
            if isinstance(dep, dict)
            and dep.get("type") in ("internal", "app", None)
            and (dep.get("app_code") or dep.get("code"))
            and str(dep.get("app_code") or dep.get("code")) != app.app_code
        }
        if dep_codes:
            dep_rows = await session.execute(
                select(CmdbBusinessApp).where(
                    CmdbBusinessApp.app_code.in_(sorted(dep_codes))
                )
            )
            dep_by_code = {app.app_code: app for app in dep_rows.scalars().all()}
            seen_dep_ids = set(confirmed_app_ids)
            for app in source_apps:
                for dep in app.dependencies or []:
                    if not isinstance(dep, dict):
                        continue
                    if dep.get("type") not in ("internal", "app", None):
                        continue
                    code = dep.get("app_code") or dep.get("code")
                    target_app = dep_by_code.get(str(code)) if code else None
                    if target_app is None or target_app.id in seen_dep_ids:
                        continue
                    seen_dep_ids.add(target_app.id)
                    target = await _get_or_create_target(
                        session,
                        change_id=change.id,
                        target_type="business_app",
                        target_id=target_app.id,
                        source="cmdb_topology",
                        status="suggested",
                        confidence="medium",
                        evidence={
                            "kind": "cmdb_dependency",
                            "from_app_id": app.id,
                            "from_app_code": app.app_code,
                            "dependency": dep,
                        },
                    )
                    touched.append(target)

    logger.info(
        "Impact targets resolved",
        extra={"change_id": change.id, "target_count": len(touched)},
    )
    return touched


async def collect_confirmed_scope(
    session: AsyncSession, change_id: int,
) -> tuple[list[int], list[str], list[int]]:
    """收集 confirmed 影响范围：(app_ids, app_codes, resource_ids)。"""
    repo = ChangeImpactTargetRepo(session)
    confirmed = await repo.list_confirmed(change_id)
    app_ids: list[int] = []
    resource_ids: list[int] = []
    for target in confirmed:
        if target.target_type == "business_app":
            app_ids.append(target.target_id)
        elif target.target_type == "resource":
            resource_ids.append(target.target_id)

    if resource_ids:
        rows = await session.execute(
            select(CmdbAppResource.app_id).where(
                CmdbAppResource.resource_id.in_(resource_ids)
            )
        )
        for row in rows.all():
            app_ids.append(row[0])

    app_ids = sorted(set(app_ids))
    app_codes: list[str] = []
    if app_ids:
        app_rows = await session.execute(
            select(CmdbBusinessApp.app_code).where(CmdbBusinessApp.id.in_(app_ids))
        )
        app_codes = [row[0] for row in app_rows.all() if row[0]]
    return app_ids, app_codes, sorted(set(resource_ids))


async def collect_affected_apps(
    session: AsyncSession, change_id: int,
) -> list[AffectedApp]:
    """返回 confirmed 影响对象映射到的业务应用（含核心链路标记），用于自动分级。"""
    app_ids, _codes, _rids = await collect_confirmed_scope(session, change_id)
    if not app_ids:
        return []
    rows = await session.execute(
        select(CmdbBusinessApp).where(CmdbBusinessApp.id.in_(app_ids))
    )
    return [
        AffectedApp(
            app_id=app.id,
            name=app.name,
            critical=_is_critical_app(app),
        )
        for app in rows.scalars().all()
    ]


async def validate_target_exists(
    session: AsyncSession, target_type: str, target_id: int,
) -> None:
    """校验影响对象真实存在（手工添加与 AI 回写共用）。"""
    if target_type == "business_app":
        app = await session.get(CmdbBusinessApp, target_id)
        if app is None:
            raise ValidationError(f"business app not found: {target_id}")
    elif target_type == "resource":
        res = await session.get(CmdbResource, target_id)
        if res is None or res.deleted_at is not None:
            raise ValidationError(f"resource not found: {target_id}")
    else:
        raise ValidationError(f"invalid target_type: {target_type}")
