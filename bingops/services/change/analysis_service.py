"""AI 分析回写服务（docs/change-management-design.md §9.2，仅写 suggested 不碰 confirmed）。"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from bingops.core.exceptions import NotFoundError, ValidationError
from bingops.models.change.analysis import ChangeAnalysis
from bingops.models.change.request import ChangeImpactTarget
from bingops.repositories.change.request_repo import (
    ChangeEventRepo,
    ChangeImpactTargetRepo,
    ChangeRequestRepo,
)
from bingops.repositories.change.verification_repo import ChangeAnalysisRepo
from bingops.schemas.change.analysis import AgentAnalysisCreate, ImpactCandidate
from bingops.services.change import impact_resolver

logger = logging.getLogger(f"bingops.{__name__}")


async def submit_agent_analysis(
    session: AsyncSession, change_id: int, payload: AgentAnalysisCreate,
) -> ChangeAnalysis:
    """写入分析记录、候选影响对象（source=ai_agent/status=suggested）与事件。"""
    change = await ChangeRequestRepo(session).get_by_id(change_id)
    if change is None:
        raise NotFoundError("ChangeRequest", str(change_id))

    candidates: list[ImpactCandidate] = list(payload.impact_candidates)
    if not candidates and isinstance(payload.result.get("impact_candidates"), list):
        try:
            candidates = [
                ImpactCandidate.model_validate(item)
                for item in payload.result["impact_candidates"]
            ]
        except Exception as exc:
            raise ValidationError(f"invalid impact_candidates in result: {exc}") from exc

    for cand in candidates:
        await impact_resolver.validate_target_exists(
            session, cand.target_type, cand.target_id,
        )

    result_data = dict(payload.result)
    if payload.new_dependencies:
        result_data["new_dependencies"] = [
            item.model_dump(mode="json") for item in payload.new_dependencies
        ]

    analysis = await ChangeAnalysisRepo(session).create(ChangeAnalysis(
        change_id=change_id,
        analysis_type=payload.analysis_type,
        status="succeeded",
        result=result_data,
        model_name=payload.model_name,
        prompt_version=payload.prompt_version,
    ))

    target_repo = ChangeImpactTargetRepo(session)
    created = 0
    for cand in candidates:
        existing = await target_repo.get_by_unique(
            change_id, cand.target_type, cand.target_id,
        )
        if existing is not None:
            # 已存在同目标不覆盖（不修改 confirmed 行）
            continue
        await target_repo.create(ChangeImpactTarget(
            change_id=change_id,
            target_type=cand.target_type,
            target_id=cand.target_id,
            source="ai_agent",
            status="suggested",
            confidence=cand.confidence,
            evidence=cand.evidence or {},
        ))
        created += 1

    await ChangeEventRepo(session).add(
        change_id,
        actor_type="system",
        action="agent_analysis_submitted",
        payload={
            "analysis_id": analysis.id,
            "analysis_type": payload.analysis_type,
            "candidate_count": created,
            "new_dependency_count": len(payload.new_dependencies),
        },
    )
    await session.commit()
    logger.info(
        "Agent change analysis stored",
        extra={
            "change_id": change_id,
            "analysis_id": analysis.id,
            "candidate_count": created,
        },
    )
    return analysis
