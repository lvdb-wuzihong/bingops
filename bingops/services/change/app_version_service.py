"""从 CMDB 读取业务应用当前部署版本（解析 k8s_workload.fields.images 的镜像 tag）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.exceptions import NotFoundError
from bingops.models.cmdb.app_resource import CmdbAppResource
from bingops.models.cmdb.business_app import CmdbBusinessApp
from bingops.models.cmdb.model import CmdbModel
from bingops.models.cmdb.resource import CmdbResource
from bingops.models.cmdb.tag import CmdbResourceTag

logger = logging.getLogger(f"bingops.{__name__}")

ENV_TAG_KEYS = ("env", "k8s:env")


@dataclass(frozen=True)
class ParsedImage:
    image: str
    repository: str
    tag: str | None


def parse_image(image: str) -> ParsedImage:
    """解析镜像字符串为 <repo, tag>；digest（@sha256:...）不当作 tag。"""
    raw = (image or "").strip()
    if not raw:
        return ParsedImage(image=raw, repository="", tag=None)
    without_digest = raw.split("@", 1)[0]
    slash = without_digest.rfind("/")
    colon = without_digest.rfind(":")
    if colon > slash:
        repository = without_digest[:colon]
        tag = without_digest[colon + 1:].strip() or None
        return ParsedImage(image=raw, repository=repository, tag=tag)
    return ParsedImage(image=raw, repository=without_digest, tag=None)


def extract_image_tag(image: str) -> str | None:
    """仅提取镜像 tag；registry 端口中的冒号不会被误当 tag 分隔符。"""
    return parse_image(image).tag


def _pick_tag(images: list[str], app_code: str, resource_name: str) -> tuple[str | None, list[str]]:
    """按镜像仓库名与 app_code/resource_name 的匹配度挑选主镜像 tag。"""
    parsed = [parse_image(i) for i in images if isinstance(i, str)]
    tags = [p.tag for p in parsed if p.tag]
    if not tags:
        return None, []

    app_lower = (app_code or "").lower()
    name_lower = (resource_name or "").lower()

    def _score(item: ParsedImage) -> int:
        repo = item.repository.lower().rsplit("/", 1)[-1]
        score = 0
        if app_lower and app_lower in repo:
            score += 2
        if name_lower and name_lower in repo:
            score += 1
        return score

    tagged = [p for p in parsed if p.tag]
    tagged.sort(key=_score, reverse=True)
    return tagged[0].tag, tags


async def _load_env_tags(session: AsyncSession, resource_ids: list[int]) -> dict[int, set[str]]:
    if not resource_ids:
        return {}
    rows = await session.execute(
        select(CmdbResourceTag.resource_id, CmdbResourceTag.tag_key, CmdbResourceTag.tag_value)
        .where(
            CmdbResourceTag.resource_id.in_(resource_ids),
            CmdbResourceTag.tag_key.in_(ENV_TAG_KEYS),
        )
    )
    result: dict[int, set[str]] = {}
    for resource_id, _key, value in rows.all():
        if value:
            result.setdefault(resource_id, set()).add(value)
    return result


async def get_app_current_version(
    session: AsyncSession,
    business_app_id: int,
    env: str | None = None,
) -> dict:
    """读取业务应用当前版本（从关联的 k8s_workload 镜像 tag 解析）。"""
    app = await session.get(CmdbBusinessApp, business_app_id)
    if app is None:
        raise NotFoundError("CmdbBusinessApp", str(business_app_id))

    rows = await session.execute(
        select(CmdbResource)
        .join(CmdbAppResource, CmdbAppResource.resource_id == CmdbResource.id)
        .join(CmdbModel, CmdbModel.id == CmdbResource.model_id)
        .where(
            CmdbAppResource.app_id == business_app_id,
            CmdbModel.code == "k8s_workload",
            CmdbResource.deleted_at.is_(None),
        )
        .order_by(CmdbResource.id.asc())
    )
    resources = list(rows.scalars().all())

    env_filter_applied = False
    if env and resources:
        env_map = await _load_env_tags(session, [r.id for r in resources])
        matched = [r for r in resources if env in env_map.get(r.id, set())]
        if matched:
            resources = matched
            env_filter_applied = True
        elif all(not env_map.get(r.id) for r in resources):
            # 资源尚未打 env 标签：按未过滤兜底，避免环境过滤导致永远查不到
            env_filter_applied = False
        else:
            resources = []
            env_filter_applied = True

    workloads: list[dict] = []
    for resource in resources:
        fields = resource.fields or {}
        raw_images = fields.get("images") or []
        images = [str(i) for i in raw_images if isinstance(i, str) and i.strip()]
        tag, tags = _pick_tag(images, app.app_code, resource.name)
        workloads.append({
            "resource_id": resource.id,
            "name": resource.name,
            "namespace": fields.get("namespace") or fields.get("_namespace") or "",
            "images": images,
            "tag": tag,
            "tags": tags,
            "synced_at": resource.synced_at.isoformat() if resource.synced_at else None,
        })

    current_version = next((w["tag"] for w in workloads if w["tag"]), None)
    observed_times = [
        r.synced_at for r in resources if r.synced_at is not None
    ]
    latest_synced_at = max(observed_times).isoformat() if observed_times else None
    return {
        "business_app_id": app.id,
        "app_code": app.app_code,
        "app_name": app.name,
        "env": env,
        "env_filter_applied": env_filter_applied,
        "current_version": current_version,
        "resolved": current_version is not None,
        "source": "cmdb_k8s_workload",
        "observed_at": latest_synced_at,
        "workloads": workloads,
    }
