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
_ENV_ALIASES = {
    "prod": "prod", "production": "prod", "prd": "prod",
    "test": "test", "testing": "test", "qa": "test", "uat": "test",
    "staging": "staging", "stage": "staging",
    "dev": "dev", "development": "dev",
}


def normalize_env(value: str | None) -> str | None:
    """归一化环境值（production→prod / testing→test 等）；无法识别时返回原小写值。"""
    raw = (value or "").strip().lower()
    if not raw:
        return None
    return _ENV_ALIASES.get(raw, raw)


def infer_workload_env(
    name: str, namespace: str, env_tags: set[str] | None = None,
) -> tuple[str | None, str | None]:
    """推断工作负载所属环境：env 标签 > namespace > 工作负载名称。"""
    for tag in sorted(env_tags or set()):
        normalized = normalize_env(tag)
        if normalized:
            return normalized, "tag"
    for source, text in (("namespace", namespace), ("name", name)):
        normalized = normalize_env(text)
        if normalized and normalized in _ENV_ALIASES.values():
            return normalized, source
        for token in text.replace("_", "-").replace(".", "-").split("-"):
            mapped = normalize_env(token)
            if mapped in _ENV_ALIASES.values():
                return mapped, source
    return None, None


def choose_current_version(workloads: list[dict]) -> tuple[str | None, bool, str]:
    """从工作量列表选择当前版本；多环境/多版本无法区分时不猜值。"""
    tags = [w["tag"] for w in workloads if w.get("tag")]
    unique_tags = list(dict.fromkeys(tags))
    if len(unique_tags) == 1:
        return unique_tags[0], True, "resolved"
    if not unique_tags:
        return None, False, "no_image_tag"
    envs = {w.get("env") for w in workloads if w.get("env")}
    if len(envs) > 1:
        return None, False, "multiple_environments"
    return None, False, "multiple_versions"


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

    env_info: dict[int, tuple[str | None, str | None]] = {}
    env_map = await _load_env_tags(session, [r.id for r in resources]) if resources else {}
    for resource in resources:
        fields = resource.fields or {}
        env_info[resource.id] = infer_workload_env(
            resource.name,
            str(fields.get("namespace") or ""),
            env_map.get(resource.id),
        )

    env_filter_applied = False
    if env and resources:
        query_env = normalize_env(env) or env.strip().lower()
        matched = [
            r for r in resources
            if env_info.get(r.id, (None, None))[0] == query_env
        ]
        if matched:
            resources = matched
            env_filter_applied = True
        elif all(env_info.get(r.id, (None, None))[0] is None for r in resources):
            # 资源无任何环境线索（无标签/namespace/名称无法推断）：保持未过滤兜底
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
        workload_env, env_source = env_info.get(resource.id, (None, None))
        workloads.append({
            "resource_id": resource.id,
            "name": resource.name,
            "namespace": fields.get("namespace") or fields.get("_namespace") or "",
            "env": workload_env,
            "env_source": env_source,
            "images": images,
            "tag": tag,
            "tags": tags,
            "synced_at": resource.synced_at.isoformat() if resource.synced_at else None,
        })

    current_version, resolved, resolution_reason = choose_current_version(workloads)
    environment_versions: dict[str, str] = {}
    for workload in workloads:
        if workload["env"] and workload["tag"]:
            environment_versions.setdefault(workload["env"], workload["tag"])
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
        "resolved": resolved,
        "resolution_reason": resolution_reason,
        "environment_versions": environment_versions,
        "source": "cmdb_k8s_workload",
        "observed_at": latest_synced_at,
        "workloads": workloads,
    }
