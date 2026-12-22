"""变更单生命周期编排：建单/详情/取消/重算/门禁预检/影响对象维护。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.config import settings
from bingops.core.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from bingops.models.change.request import (
    ChangeFile,
    ChangeImpactTarget,
    ChangeRequest,
)
from bingops.models.cmdb.business_app import CmdbBusinessApp
from bingops.models.user import User
from bingops.repositories.change.approval_repo import ChangeApprovalRepo
from bingops.repositories.change.request_repo import (
    ChangeEventRepo,
    ChangeExecutionEventRepo,
    ChangeExecutionRepo,
    ChangeFileRepo,
    ChangeGateDecisionRepo,
    ChangeImpactTargetRepo,
    ChangeRequestRepo,
    ChangeTicketLinkRepo,
)
from bingops.repositories.change.verification_repo import (
    ChangeAnalysisRepo,
    VerificationStageRepo,
)
from bingops.schemas.change.analysis import analysis_to_response
from bingops.schemas.change.approval import approval_to_response
from bingops.schemas.change.request import (
    ChangeCreate,
    ChangeDetailResponse,
    GatePreviewRequest,
    GatePreviewResponse,
    ImpactTargetAdd,
    ImpactTargetPatch,
    change_to_response,
    event_to_response,
    execution_to_response,
    file_to_response,
    gate_decision_to_response,
    impact_target_to_response,
    ticket_link_to_response,
    verification_stage_to_response,
)
from bingops.services.change import (
    app_version_service,
    gate_service,
    impact_resolver,
    state,
    verification_service,
)
from bingops.services.change.gate import GateDecision, GateInput, evaluate_gate
from bingops.services.change.grading import (
    GradingFile,
    GradingInput,
    GradingResult,
    grade_change,
)
from bingops.services.change.permissions import user_has_permission
from bingops.services.change.providers.incident import get_incident_provider
from bingops.services.change.providers.notifier import notify_change_creator

logger = logging.getLogger(f"bingops.{__name__}")


async def _get_change_or_fail(
    session: AsyncSession, change_id: int, *, for_update: bool = False,
) -> ChangeRequest:
    repo = ChangeRequestRepo(session)
    change = (
        await repo.get_for_update(change_id) if for_update
        else await repo.get_by_id(change_id)
    )
    if change is None:
        raise NotFoundError("ChangeRequest", str(change_id))
    return change


async def create_change(
    session: AsyncSession, payload: ChangeCreate, operator: User,
) -> ChangeRequest:
    """创建变更单（轻量提交）：带出主应用/当前版本与依赖建议，进入待确认。

    不再建单即分级/初始化验证阶段；由 confirm_change 在人工确认影响范围后执行分级与门禁。
    """
    repo = ChangeRequestRepo(session)

    business_app_ids = list(dict.fromkeys(payload.business_app_ids))
    primary_app_id = payload.primary_business_app_id
    if primary_app_id is None and business_app_ids:
        primary_app_id = business_app_ids[0]
    primary_app: CmdbBusinessApp | None = None
    if primary_app_id is not None:
        primary_app = await session.get(CmdbBusinessApp, primary_app_id)
        if primary_app is None:
            raise NotFoundError("CmdbBusinessApp", str(primary_app_id))
        if primary_app.id not in business_app_ids:
            business_app_ids.insert(0, primary_app.id)

    repo_url = payload.repo_url or (primary_app.repo_url if primary_app else None)
    previous_code_ref = (payload.previous_code_ref or "").strip()
    auto_version_info: dict | None = None
    if not previous_code_ref and primary_app is not None:
        try:
            auto_version_info = await app_version_service.get_app_current_version(
                session, primary_app.id,
            )
        except Exception:
            logger.warning(
                "Failed to auto resolve current version",
                extra={"business_app_id": primary_app.id},
            )
        else:
            if auto_version_info.get("resolved") and auto_version_info.get("current_version"):
                previous_code_ref = str(auto_version_info["current_version"])

    title = (payload.title or "").strip()
    if not title:
        if primary_app is not None:
            title = (
                f"{primary_app.name} 发布 {payload.code_ref}".strip()
                if payload.code_ref else f"{primary_app.name} 变更"
            )
        elif payload.code_ref:
            title = f"发布 {payload.code_ref}"
        else:
            title = "未命名变更"
    title = title[:256]

    change = ChangeRequest(
        change_no="",
        title=title,
        description=payload.description,
        source=payload.source,
        declared_type=payload.declared_type,
        determined_type="normal",
        fix_kind=payload.fix_kind,
        emergency_justification=payload.emergency_justification,
        risk_level="low",
        creator_id=operator.id,
        rollback_cmd=payload.rollback_cmd,
        primary_business_app_id=primary_app.id if primary_app else None,
        code_ref=payload.code_ref,
        previous_code_ref=previous_code_ref,
        external_url=payload.external_url,
        repo_url=repo_url,
        gray_scale=list(payload.gray_scale),
        observe_secs=payload.observe_secs,
        high_priority=payload.high_priority,
        status="created",
        requires_approval=False,
        grading_snapshot={},
    )
    change = await repo.create(change)
    change.change_no = f"CHG-{change.id:08d}"
    await repo.update(change)

    file_repo = ChangeFileRepo(session)
    for file_in in payload.files:
        await file_repo.create(ChangeFile(
            change_id=change.id,
            file_path=file_in.file_path,
            file_kind=file_in.file_kind,
            additions=file_in.additions,
            deletions=file_in.deletions,
        ))

    # 确定性解析影响对象：主应用显式确认 + repo_url 匹配 + CMDB 依赖建议（suggested）
    touched = await impact_resolver.resolve_and_store(
        session,
        change,
        repo_url=repo_url,
        business_app_ids=business_app_ids,
        resource_ids=payload.resource_ids,
    )

    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change.id,
        actor_type="user",
        actor_id=operator.id,
        action="created",
        payload={
            "declared_type": change.declared_type,
            "fix_kind": change.fix_kind,
            "primary_business_app_id": change.primary_business_app_id,
            "previous_code_ref": change.previous_code_ref,
            "code_ref": change.code_ref,
            "auto_version_resolved": bool(
                auto_version_info and auto_version_info.get("resolved")
            ),
            "impact_target_count": len(touched),
        },
    )
    for target_status, reason in (
        ("collecting", "开始采集文件变更与影响范围"),
        ("pending_confirmation", "等待确认文件变更与影响范围"),
    ):
        old_status = change.status
        state.assert_transition(old_status, target_status)
        change.status = target_status
        change.status_reason = reason
        await repo.update(change)
        await event_repo.add(
            change.id,
            actor_type="system",
            action="status_changed",
            from_status=old_status,
            to_status=target_status,
            payload={"reason": reason},
        )

    await session.commit()
    logger.info(
        "Change request created",
        extra={
            "change_id": change.id,
            "change_no": change.change_no,
            "primary_business_app_id": change.primary_business_app_id,
            "creator_id": operator.id,
        },
    )
    await notify_change_creator(
        session,
        change,
        title="变更单已提交，待确认",
        content=(
            f"**变更单**\n{change.change_no}\n"
            f"**标题**\n{change.title}\n"
            f"**主应用**\n{primary_app.name if primary_app else '-'}\n"
            f"**版本**\n{change.previous_code_ref or '-'} → {change.code_ref or '-'}\n"
            f"**当前状态**\n待确认（请确认影响范围/文件变更后提交门禁）"
        ),
        scene="created",
    )
    return change


async def _grade_and_snapshot(
    session: AsyncSession, change: ChangeRequest, files: list[ChangeFile],
) -> tuple[GradingResult, dict]:
    """基于当前 confirmed 影响范围与文件明细重新执行自动分级。"""
    affected_apps = await impact_resolver.collect_affected_apps(session, change.id)
    app_ids, app_codes, resource_ids = await impact_resolver.collect_confirmed_scope(
        session, change.id,
    )
    has_p1 = await get_incident_provider().has_active_p1_incident(
        session, app_ids=app_ids, app_codes=app_codes, resource_ids=resource_ids,
    )
    grading = grade_change(GradingInput(
        files=[
            GradingFile(
                file_path=f.file_path,
                file_kind=f.file_kind,
                additions=f.additions,
                deletions=f.deletions,
            )
            for f in files
        ],
        affected_apps=affected_apps,
        declared_type=change.declared_type,
        fix_kind=change.fix_kind,
        has_active_p1_incident=has_p1,
        line_upgrade_threshold=settings.change_line_upgrade_threshold,
    ))
    snapshot = grading.to_snapshot()
    snapshot["affected_app_ids"] = app_ids
    snapshot["has_active_p1_incident"] = has_p1
    change.determined_type = grading.determined_type
    change.risk_level = grading.risk_level
    change.requires_approval = grading.requires_approval
    change.grading_snapshot = snapshot
    return grading, snapshot


async def confirm_change(
    session: AsyncSession, change_id: int, operator: User,
) -> dict:
    """人工确认影响范围/文件变更：重新分级，按配置进入验证或直接门禁裁决。"""
    change = await _get_change_or_fail(session, change_id, for_update=True)
    if change.status != "pending_confirmation":
        raise ValidationError(
            f"confirm is only allowed in pending_confirmation (status={change.status})"
        )
    app_ids, _app_codes, resource_ids = await impact_resolver.collect_confirmed_scope(
        session, change_id,
    )
    if not app_ids and not resource_ids:
        raise ValidationError("请先确认至少一个影响业务应用或资源")

    files = await ChangeFileRepo(session).list_by_change(change_id)
    _grading, snapshot = await _grade_and_snapshot(session, change, files)
    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change.id,
        actor_type="user",
        actor_id=operator.id,
        action="confirmed",
        payload={
            "determined_type": change.determined_type,
            "risk_level": change.risk_level,
            "requires_approval": change.requires_approval,
            "grading": snapshot,
            "confirmed_app_count": len(app_ids),
            "confirmed_resource_count": len(resource_ids),
            "file_count": len(files),
        },
    )

    old_status = change.status
    if settings.change_verification_enabled:
        state.assert_transition(old_status, "verifying")
        change.status = "verifying"
        change.status_reason = "已确认，等待 CI 验证"
        await ChangeRequestRepo(session).update(change)
        await verification_service.initialize_stages(session, change)
        await event_repo.add(
            change.id,
            actor_type="system",
            action="status_changed",
            from_status=old_status,
            to_status="verifying",
            payload={"reason": change.status_reason},
        )
        await session.commit()
        logger.info(
            "Change confirmed, waiting CI verification",
            extra={"change_id": change_id, "user_id": operator.id},
        )
        return await build_change_detail(session, change)

    state.assert_transition(old_status, "pending_gate")
    change.status = "pending_gate"
    change.status_reason = "确认完成，进入门禁裁决"
    await ChangeRequestRepo(session).update(change)
    await event_repo.add(
        change.id,
        actor_type="system",
        action="status_changed",
        from_status=old_status,
        to_status="pending_gate",
        payload={"reason": change.status_reason},
    )
    await session.flush()
    await gate_service.evaluate_and_apply_gate(
        session,
        change,
        decision_type="initial",
        actor_type="user",
        actor_id=operator.id,
    )
    await session.commit()
    logger.info(
        "Change confirmed and gate evaluated",
        extra={
            "change_id": change_id,
            "user_id": operator.id,
            "final_status": change.status,
        },
    )
    await verification_service.notify_gate_result(session, change)
    return await build_change_detail(session, change)


async def build_change_detail(session: AsyncSession, change: ChangeRequest) -> dict:
    """组装变更详情响应（基础信息 + 文件/影响对象/阶段/决策/审批/事件/关联/分析）。"""
    files = await ChangeFileRepo(session).list_by_change(change.id)
    targets = await ChangeImpactTargetRepo(session).list_by_change(change.id)
    stages = await VerificationStageRepo(session).list_by_change(change.id)
    latest_decision = await ChangeGateDecisionRepo(session).get_latest_by_change(change.id)
    approvals = await ChangeApprovalRepo(session).list_by_change(change.id)
    events = await ChangeEventRepo(session).list_by_change(change.id)
    ticket_links = await ChangeTicketLinkRepo(session).list_by_change(change.id)
    executions = await ChangeExecutionRepo(session).list_by_change(change.id)
    execution_event_repo = ChangeExecutionEventRepo(session)
    executions_data = [
        execution_to_response(
            execution, await execution_event_repo.list_by_execution(execution.id),
        )
        for execution in executions
    ]
    analyses = await ChangeAnalysisRepo(session).list_by_change(change.id)

    base = change_to_response(change)
    base.update({
        "files": [file_to_response(f) for f in files],
        "impact_targets": [impact_target_to_response(t) for t in targets],
        "verification_stages": [verification_stage_to_response(s) for s in stages],
        "latest_gate_decision": (
            gate_decision_to_response(latest_decision) if latest_decision is not None else None
        ),
        "approvals": [approval_to_response(a, change) for a in approvals],
        "events": [event_to_response(e) for e in events],
        "ticket_links": [ticket_link_to_response(link) for link in ticket_links],
        "executions": executions_data,
        "analyses": [analysis_to_response(a) for a in analyses],
    })
    return ChangeDetailResponse.model_validate(base).model_dump(mode="json")


async def get_change_detail(session: AsyncSession, change_id: int) -> dict:
    change = await _get_change_or_fail(session, change_id)
    return await build_change_detail(session, change)


async def list_changes(
    session: AsyncSession,
    *,
    status: str | None = None,
    determined_type: str | None = None,
    risk_level: str | None = None,
    business_app_id: int | None = None,
    creator_id: int | None = None,
    keyword: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    """分页列表，返回已序列化响应。"""
    changes, total = await ChangeRequestRepo(session).list_changes(
        status=status,
        determined_type=determined_type,
        risk_level=risk_level,
        business_app_id=business_app_id,
        creator_id=creator_id,
        keyword=keyword,
        created_from=created_from,
        created_to=created_to,
        page=page,
        page_size=page_size,
    )
    return [change_to_response(change) for change in changes], total


async def cancel_change(session: AsyncSession, change_id: int, operator: User) -> dict:
    """取消变更（创建人/管理权限；仅未执行前允许状态）。"""
    change = await _get_change_or_fail(session, change_id, for_update=True)
    if operator.id != change.creator_id and not user_has_permission(operator, "change:manage"):
        raise PermissionDeniedError("只有创建人或具备 change:manage 的用户可以取消变更")
    old_status = change.status
    state.assert_transition(old_status, "cancelled")
    change.status = "cancelled"
    change.status_reason = "用户取消变更"
    await ChangeRequestRepo(session).update(change)

    approval_repo = ChangeApprovalRepo(session)
    for approval in await approval_repo.list_pending_for_change(change_id):
        approval.status = "cancelled"
        await approval_repo.update(approval)

    await ChangeEventRepo(session).add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="status_changed",
        from_status=old_status,
        to_status="cancelled",
        payload={"reason": change.status_reason},
    )
    await session.commit()
    logger.info(
        "Change request cancelled",
        extra={"change_id": change_id, "user_id": operator.id},
    )
    return await build_change_detail(session, change)


async def recheck_change(session: AsyncSession, change_id: int, operator: User) -> dict:
    """重新执行门禁裁决（pending_gate 重新裁决；frozen/queued 恢复/退回）。"""
    change = await _get_change_or_fail(session, change_id, for_update=True)
    if change.status not in ("pending_gate", "frozen", "queued"):
        raise ValidationError(
            f"recheck is only allowed in pending_gate/frozen/queued "
            f"(current status={change.status})"
        )
    now = datetime.now(UTC)
    if change.status == "pending_gate":
        await gate_service.evaluate_and_apply_gate(
            session,
            change,
            decision_type="recheck",
            actor_type="user",
            actor_id=operator.id,
            now=now,
        )
        await session.commit()
        return await build_change_detail(session, change)

    decision = await gate_service.compute_gate_decision(session, change, now)
    if (
        "provider_degraded" in decision.rules_triggered
        or decision.target_status == "pending_approval"
    ):
        await gate_service.apply_gate_decision(
            session,
            change,
            decision,
            decision_type="recheck",
            actor_type="user",
            actor_id=operator.id,
            now=now,
        )
        await session.commit()
        return await build_change_detail(session, change)

    decision_row = await gate_service.save_gate_decision(
        session, change.id, decision, "recheck",
    )
    event_repo = ChangeEventRepo(session)
    await event_repo.add(
        change.id,
        actor_type="user",
        actor_id=operator.id,
        action="gate_decided",
        payload={
            "decision_id": decision_row.id,
            "approved": decision.approved,
            "target_status": decision.target_status,
            "reason": decision.reason,
            "rules_triggered": decision.rules_triggered,
        },
    )

    old_status = change.status
    if old_status == "frozen":
        if decision.target_status != "frozen":
            state.assert_transition("frozen", "queued")
            change.status = "queued"
            change.status_reason = "冻结条件解除，进入解冻配额队列"
            change.frozen_at = None
            change.gray_scale = list(decision.gray_scale)
            change.observe_secs = decision.observe_secs
            await event_repo.add(
                change.id,
                actor_type="system",
                action="status_changed",
                from_status="frozen",
                to_status="queued",
                payload={"reason": change.status_reason},
            )
        else:
            change.status_reason = decision.reason
    else:  # queued
        if decision.target_status == "frozen":
            state.assert_transition("queued", "frozen")
            change.status = "frozen"
            change.frozen_at = now
            change.status_reason = decision.reason
            await event_repo.add(
                change.id,
                actor_type="system",
                action="status_changed",
                from_status="queued",
                to_status="frozen",
                payload={"reason": change.status_reason},
            )
        else:
            change.status_reason = decision.reason
            await event_repo.add(
                change.id,
                actor_type="system",
                action="gate_rechecked",
                payload={
                    "decision_id": decision_row.id,
                    "reason": decision.reason,
                    "rules_triggered": decision.rules_triggered,
                },
            )
    await ChangeRequestRepo(session).update(change)
    await session.commit()
    logger.info(
        "Change gate rechecked",
        extra={
            "change_id": change_id,
            "from_status": old_status,
            "to_status": change.status,
            "user_id": operator.id,
        },
    )
    return await build_change_detail(session, change)


async def gate_preview(session: AsyncSession, payload: GatePreviewRequest) -> dict:
    """无状态门禁预检（不落库，供 CI gate 查询）。"""
    now = datetime.now(UTC)
    try:
        budgets = await gate_service.load_budgets(
            session, payload.business_app_ids, now,
        )
        decision = evaluate_gate(
            GateInput(
                determined_type=payload.determined_type,
                risk_level=payload.risk_level,
                requires_approval=payload.requires_approval,
                gray_scale=list(payload.gray_scale or []),
                observe_secs=payload.observe_secs or 0,
            ),
            budgets,
            now=now,
            config=gate_service.build_gate_config(),
        )
    except Exception as exc:
        logger.exception("Gate preview degraded to manual approval")
        decision = GateDecision(
            approved=False,
            target_status="pending_approval",
            reason="门禁数据源不可用，降级为人工审批",
            gray_scale=list(payload.gray_scale or []),
            observe_secs=payload.observe_secs or settings.change_default_observe_secs,
            require_approval=True,
            rules_triggered=["provider_degraded"],
            budget_snapshot={"error": str(exc)},
        )
    return GatePreviewResponse(
        approved=decision.approved,
        target_status=decision.target_status,
        reason=decision.reason,
        gray_scale=decision.gray_scale,
        observe_secs=decision.observe_secs,
        require_approval=decision.require_approval,
        rules_triggered=decision.rules_triggered,
        budget_snapshot=decision.budget_snapshot,
    ).model_dump(mode="json")


async def add_impact_target(
    session: AsyncSession, change_id: int, payload: ImpactTargetAdd, operator: User,
) -> ChangeImpactTarget:
    """手工添加影响对象（source=user，status=confirmed）。"""
    change = await _get_change_or_fail(session, change_id, for_update=True)
    if state.is_terminal(change.status):
        raise ValidationError("cannot modify impact targets of a terminal change")
    await impact_resolver.validate_target_exists(
        session, payload.target_type, payload.target_id,
    )
    repo = ChangeImpactTargetRepo(session)
    now = datetime.now(UTC)
    existing = await repo.get_by_unique(change_id, payload.target_type, payload.target_id)
    if existing is not None:
        existing.status = "confirmed"
        existing.source = "user"
        existing.confirmed_by = operator.id
        existing.confirmed_at = now
        existing.evidence = {**(existing.evidence or {}), "manual": True}
        target = await repo.update(existing)
    else:
        target = await repo.create(ChangeImpactTarget(
            change_id=change_id,
            target_type=payload.target_type,
            target_id=payload.target_id,
            source="user",
            status="confirmed",
            evidence={"kind": "manual"},
            confirmed_by=operator.id,
            confirmed_at=now,
        ))
    await ChangeEventRepo(session).add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="impact_target_added",
        payload={
            "target_id": target.id,
            "target_type": target.target_type,
            "object_id": target.target_id,
        },
    )
    await session.commit()
    logger.info(
        "Impact target added",
        extra={"change_id": change_id, "target_id": target.id},
    )
    return target


async def patch_impact_target(
    session: AsyncSession,
    change_id: int,
    target_id: int,
    payload: ImpactTargetPatch,
    operator: User,
) -> ChangeImpactTarget:
    """确认/拒绝 suggested 影响对象。"""
    await _get_change_or_fail(session, change_id, for_update=True)
    repo = ChangeImpactTargetRepo(session)
    target = await repo.get_by_id(target_id)
    if target is None or target.change_id != change_id:
        raise NotFoundError("ChangeImpactTarget", str(target_id))
    target.status = payload.status
    if payload.status == "confirmed":
        target.confirmed_by = operator.id
        target.confirmed_at = datetime.now(UTC)
    else:
        target.confirmed_by = None
        target.confirmed_at = None
    target = await repo.update(target)
    await ChangeEventRepo(session).add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="impact_target_updated",
        payload={"target_id": target.id, "status": target.status},
    )
    await session.commit()
    logger.info(
        "Impact target updated",
        extra={"change_id": change_id, "target_id": target_id, "status": target.status},
    )
    return target


async def list_change_files(
    session: AsyncSession, change_id: int,
) -> list[ChangeFile]:
    """列出变更文件明细（MCP/Agent 只读使用）。"""
    await _get_change_or_fail(session, change_id)
    return await ChangeFileRepo(session).list_by_change(change_id)


async def list_change_impact_targets(
    session: AsyncSession, change_id: int,
) -> list[ChangeImpactTarget]:
    """列出变更影响对象（MCP/Agent 只读使用）。"""
    await _get_change_or_fail(session, change_id)
    return await ChangeImpactTargetRepo(session).list_by_change(change_id)


async def resolve_impacts(
    session: AsyncSession, change_id: int, operator: User,
) -> list[ChangeImpactTarget]:
    """重新运行确定性 impact_resolver（保留人工确认结果）。"""
    change = await _get_change_or_fail(session, change_id, for_update=True)
    if state.is_terminal(change.status):
        raise ValidationError("cannot re-resolve impact targets of a terminal change")
    repo = ChangeImpactTargetRepo(session)
    confirmed = await repo.list_confirmed(change_id)
    app_ids = [t.target_id for t in confirmed if t.target_type == "business_app"]
    resource_ids = [t.target_id for t in confirmed if t.target_type == "resource"]
    touched = await impact_resolver.resolve_and_store(
        session,
        change,
        repo_url=change.repo_url,
        business_app_ids=app_ids,
        resource_ids=resource_ids,
    )
    await ChangeEventRepo(session).add(
        change_id,
        actor_type="user",
        actor_id=operator.id,
        action="impact_resolved",
        payload={"target_count": len(touched)},
    )
    await session.commit()
    logger.info(
        "Impact targets resolved",
        extra={"change_id": change_id, "target_count": len(touched)},
    )
    return touched
