"""变更文件差异采集：外部 Git Diff 服务同步 / CI 上报。"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.config import settings
from bingops.core.exceptions import (
    ExternalServiceError,
    NotFoundError,
    ValidationError,
)
from bingops.models.change.request import ChangeFile, ChangeRequest
from bingops.models.cmdb.business_app import CmdbBusinessApp
from bingops.repositories.change.request_repo import (
    ChangeEventRepo,
    ChangeFileRepo,
    ChangeRequestRepo,
)
from bingops.schemas.change.request import file_to_response
from bingops.schemas.change.verification import CiDiffReportRequest, DiffFileItem
from bingops.services.change import app_version_service, state

logger = logging.getLogger(f"bingops.{__name__}")

_CONFIG_SUFFIXES = {
    ".yaml", ".yml", ".properties", ".conf", ".config", ".ini", ".cfg",
    ".json", ".xml", ".toml", ".env",
}
_CODE_SUFFIXES = {
    ".java", ".kt", ".kts", ".scala", ".groovy", ".py", ".go", ".ts", ".tsx",
    ".js", ".jsx", ".vue", ".rb", ".php", ".cs", ".c", ".cc", ".cpp", ".h",
    ".hpp", ".sh", ".bash", ".sql",  # .sql 在下方的 schema 分支优先命中
}


def infer_file_kind(file_path: str) -> str:
    """按路径/后缀推断文件类型（config/code/schema/other）。"""
    normalized = (file_path or "").replace("\\", "/").strip()
    p = PurePosixPath(normalized)
    name = p.name.lower()
    suffix = p.suffix.lower()
    if suffix == ".sql":
        return "schema"
    if suffix in _CONFIG_SUFFIXES or (
        name.startswith("application") and suffix in {".properties", ".yml", ".yaml"}
    ):
        return "config"
    if suffix in _CODE_SUFFIXES:
        return "code"
    return "other"


def _is_diff_editable(status: str) -> bool:
    return status in ("collecting", "pending_confirmation")


async def _replace_files(
    session: AsyncSession,
    change: ChangeRequest,
    items: list[DiffFileItem],
) -> list[ChangeFile]:
    file_repo = ChangeFileRepo(session)
    await file_repo.delete_by_change(change.id)
    created: list[ChangeFile] = []
    seen: set[str] = set()
    for item in items:
        path = item.file_path.strip()
        if not path or path in seen:
            continue
        seen.add(path)
        kind = item.file_kind or infer_file_kind(path)
        created.append(await file_repo.create(ChangeFile(
            change_id=change.id,
            file_path=path,
            file_kind=kind,
            additions=item.additions,
            deletions=item.deletions,
        )))
    return created


async def _finish_sync(
    session: AsyncSession,
    change: ChangeRequest,
    files: list[ChangeFile],
    *,
    source: str,
    base_ref: str | None,
    head_ref: str | None,
    actor_type: str,
    actor_id: int | None,
) -> dict:
    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change.id,
        actor_type=actor_type,
        actor_id=actor_id,
        action="diff_synced",
        payload={
            "source": source,
            "base_ref": base_ref,
            "head_ref": head_ref,
            "file_count": len(files),
        },
    )
    if change.status == "collecting":
        old_status = change.status
        state.assert_transition(old_status, "pending_confirmation")
        change.status = "pending_confirmation"
        change.status_reason = "文件变更已同步，等待确认影响范围"
        await ChangeRequestRepo(session).update(change)
        await event_repo.add(
            change.id,
            actor_type="system",
            action="status_changed",
            from_status=old_status,
            to_status="pending_confirmation",
            payload={"reason": change.status_reason},
        )
    return {
        "change_id": change.id,
        "change_no": change.change_no,
        "change_status": change.status,
        "synced": True,
        "source": source,
        "base_ref": base_ref or "",
        "head_ref": head_ref or "",
        "file_count": len(files),
        "files": [file_to_response(f) for f in files],
    }


async def _resolve_base_and_repo(
    session: AsyncSession,
    change: ChangeRequest,
    *,
    base_ref: str | None = None,
) -> tuple[str | None, str]:
    repo_url = change.repo_url
    previous = (base_ref or change.previous_code_ref or "").strip()
    if change.primary_business_app_id is not None:
        app = await session.get(CmdbBusinessApp, change.primary_business_app_id)
        if app is not None:
            if not repo_url and app.repo_url:
                repo_url = app.repo_url
                change.repo_url = repo_url
            if not previous:
                try:
                    version = await app_version_service.get_app_current_version(
                        session, app.id,
                    )
                except Exception:
                    logger.warning(
                        "Failed to resolve CMDB current version during diff sync",
                        extra={"change_id": change.id, "app_id": app.id},
                    )
                else:
                    if version.get("resolved") and version.get("current_version"):
                        previous = str(version["current_version"])
                        change.previous_code_ref = previous
    return repo_url, previous


async def _fetch_from_service(
    repo_url: str, base_ref: str, head_ref: str,
) -> list[DiffFileItem]:
    url = settings.change_git_diff_service_url.strip()
    headers = {"Content-Type": "application/json"}
    token = settings.change_git_diff_service_token.strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                url,
                json={
                    "repo_url": repo_url,
                    "base_ref": base_ref,
                    "head_ref": head_ref,
                },
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "Git diff service returned error",
            extra={
                "status_code": exc.response.status_code,
                "change_repo": repo_url,
            },
        )
        raise ExternalServiceError(
            "git_diff_service",
            f"HTTP {exc.response.status_code}",
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "Git diff service request failed",
            extra={"error_message": str(exc)},
        )
        raise ExternalServiceError("git_diff_service", str(exc)) from exc

    raw_files = data.get("files") if isinstance(data, dict) else data
    if not isinstance(raw_files, list):
        raise ExternalServiceError("git_diff_service", "response missing files list")
    items: list[DiffFileItem] = []
    for raw in raw_files[:2000]:
        try:
            items.append(DiffFileItem.model_validate(raw))
        except Exception as exc:
            raise ExternalServiceError(
                "git_diff_service", f"invalid file item: {exc}",
            ) from exc
    return items


async def sync_diff_for_change(
    session: AsyncSession,
    change_id: int,
    operator_id: int,
) -> dict:
    """前端按钮触发：从 Git Diff 服务拉取文件差异，或返回 CI 已上报结果。"""
    change = await ChangeRequestRepo(session).get_for_update(change_id)
    if change is None:
        raise NotFoundError("ChangeRequest", str(change_id))
    if state.is_terminal(change.status):
        raise ValidationError("cannot sync diff for a terminal change")
    if not _is_diff_editable(change.status):
        raise ValidationError(
            f"diff sync is only allowed before confirmation (status={change.status})"
        )

    repo_url, base_ref = await _resolve_base_and_repo(session, change)
    head_ref = (change.code_ref or "").strip()

    if settings.change_git_diff_service_url.strip():
        if not repo_url:
            raise ValidationError("缺少仓库地址 repo_url，无法同步文件差异")
        if not base_ref or not head_ref:
            raise ValidationError(
                "缺少新旧版本号（previous_code_ref / code_ref），无法同步文件差异"
            )
        items = await _fetch_from_service(repo_url, base_ref, head_ref)
        files = await _replace_files(session, change, items)
        result = await _finish_sync(
            session,
            change,
            files,
            source="git_diff_service",
            base_ref=base_ref,
            head_ref=head_ref,
            actor_type="user",
            actor_id=operator_id,
        )
        await session.commit()
        logger.info(
            "Change diff synced from service",
            extra={
                "change_id": change_id,
                "file_count": len(files),
                "user_id": operator_id,
            },
        )
        return result

    existing = await ChangeFileRepo(session).list_by_change(change_id)
    if existing:
        return {
            "change_id": change.id,
            "change_no": change.change_no,
            "change_status": change.status,
            "synced": True,
            "source": "ci_reported",
            "base_ref": base_ref or "",
            "head_ref": head_ref or "",
            "file_count": len(existing),
            "files": [file_to_response(f) for f in existing],
        }
    raise ExternalServiceError(
        "git_diff_service",
        "未配置 Git Diff 服务且 CI 尚未上报文件变更"
        "（配置 BINGOPS_CHANGE_DIFF_SERVICE_URL 或由 Jenkins 上报 files）",
    )


async def store_reported_diff(
    session: AsyncSession,
    change_id: int,
    payload: CiDiffReportRequest,
) -> dict:
    """CI（Jenkins，X-CI-Token）上报 git diff 文件明细。"""
    change = await ChangeRequestRepo(session).get_for_update(change_id)
    if change is None:
        raise NotFoundError("ChangeRequest", str(change_id))
    if not _is_diff_editable(change.status):
        raise ValidationError(
            f"diff report is only allowed before confirmation (status={change.status})"
        )
    if payload.base_ref and not change.previous_code_ref:
        change.previous_code_ref = payload.base_ref
    if payload.head_ref and not change.code_ref:
        change.code_ref = payload.head_ref
    files = await _replace_files(session, change, payload.files)
    result = await _finish_sync(
        session,
        change,
        files,
        source="ci",
        base_ref=payload.base_ref or change.previous_code_ref,
        head_ref=payload.head_ref or change.code_ref,
        actor_type="ci",
        actor_id=None,
    )
    await session.commit()
    logger.info(
        "CI diff files stored",
        extra={"change_id": change_id, "file_count": len(files)},
    )
    return result
