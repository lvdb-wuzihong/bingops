"""MCP 工具：变更单详情与文件/影响对象（只读，供变更分析 Agent 使用）。"""

from __future__ import annotations

from bingops.mcp._shared import clamp_limit, mcp_tool_logging, redact, session_scope
from bingops.mcp.server import mcp
from bingops.services.change import app_version_service, request_service

_FILE_FIELDS = ("id", "file_path", "file_kind", "additions", "deletions")
_TARGET_FIELDS = (
    "id", "target_type", "target_id", "source", "status", "confidence",
    "evidence", "confirmed_by", "confirmed_at",
)


def _trim_change_detail(detail: dict) -> dict:
    """裁剪详情输出（字段白名单 + 列表上限），避免整包 JSONB/时间线膨胀。"""
    whitelist = (
        "id", "change_no", "title", "description", "source", "declared_type",
        "determined_type", "fix_kind", "risk_level", "status", "status_reason",
        "requires_approval", "primary_business_app_id", "previous_code_ref",
        "repo_url", "code_ref", "external_url", "high_priority",
        "gray_scale", "observe_secs", "rollback_cmd", "grading_snapshot",
        "created_at", "updated_at",
    )
    result = {key: detail.get(key) for key in whitelist if key in detail}
    result["files"] = [
        {key: f.get(key) for key in _FILE_FIELDS}
        for f in (detail.get("files") or [])[:200]
    ]
    result["impact_targets"] = [
        {key: t.get(key) for key in _TARGET_FIELDS}
        for t in (detail.get("impact_targets") or [])[:100]
    ]
    result["verification_stages"] = [
        {
            "stage": s.get("stage"),
            "status": s.get("status"),
            "required": s.get("required"),
            "summary": s.get("summary"),
            "report_url": s.get("report_url"),
        }
        for s in (detail.get("verification_stages") or [])
    ]
    gate = detail.get("latest_gate_decision")
    if isinstance(gate, dict):
        result["latest_gate_decision"] = {
            key: gate.get(key)
            for key in (
                "decision_type", "approved", "reason", "gray_scale",
                "observe_secs", "require_approval", "budget_snapshot",
                "rules_triggered", "created_at",
            )
        }
    result["analyses"] = [
        {
            "id": a.get("id"),
            "analysis_type": a.get("analysis_type"),
            "status": a.get("status"),
            "result": a.get("result"),
            "model_name": a.get("model_name"),
            "prompt_version": a.get("prompt_version"),
            "created_at": a.get("created_at"),
        }
        for a in (detail.get("analyses") or [])[-10:]
    ]
    result["events"] = [
        {
            "action": e.get("action"),
            "from_status": e.get("from_status"),
            "to_status": e.get("to_status"),
            "payload": e.get("payload"),
            "created_at": e.get("created_at"),
        }
        for e in (detail.get("events") or [])[-20:]
    ]
    return redact(result)


@mcp.tool()
@mcp_tool_logging("get_change_detail")
async def get_change_detail(change_id: int) -> dict:
    """获取变更单详情：基础信息、文件变更、影响对象、验证阶段、门禁快照、AI 分析。

    适用场景：变更分析 Agent 做发布前风险预检/影响面分析/新依赖判断时读取上下文。
    限制：事件时间线仅返回最近 20 条、分析最近 10 条、影响对象最多 100、文件最多 200；
    敏感字段已脱敏；不含 CI/审批 Token。
    """
    async with session_scope() as session:
        detail = await request_service.get_change_detail(session, change_id)
    return _trim_change_detail(detail)


@mcp.tool()
@mcp_tool_logging("list_change_files")
async def list_change_files(change_id: int, limit: int | None = None) -> dict:
    """列出变更单的文件变更明细（路径/类型/增删行数）。

    适用场景：变更分析 Agent 读取已同步的 git diff 统计，评估风险文件与影响范围。
    限制：最多返回 100 条（按 limit 收敛），不含 diff 正文；无文件时返回空列表。
    """
    size = clamp_limit(limit, default=50, maximum=100)
    async with session_scope() as session:
        files = await request_service.list_change_files(session, change_id)
    items = [
        {key: getattr(f, key) for key in _FILE_FIELDS}
        for f in files[:size]
    ]
    return {"items": items, "total": len(files)}


@mcp.tool()
@mcp_tool_logging("list_change_impact_targets")
async def list_change_impact_targets(
    change_id: int, limit: int | None = None,
) -> dict:
    """列出变更单的影响对象（业务应用/资源，含 confirmed/suggested/rejected 与来源）。

    适用场景：Agent 区分已确认影响范围与待确认建议，避免把 suggested 当作事实。
    限制：最多返回 100 条；门禁/审批只采信 status=confirmed 的目标。
    """
    size = clamp_limit(limit, default=50, maximum=100)
    async with session_scope() as session:
        targets = await request_service.list_change_impact_targets(session, change_id)
    items = []
    for t in targets[:size]:
        item = {}
        for key in _TARGET_FIELDS:
            value = getattr(t, key)
            item[key] = value.isoformat() if hasattr(value, "isoformat") else value
        items.append(redact(item))
    return {"items": items, "total": len(targets)}


@mcp.tool()
@mcp_tool_logging("get_app_current_version")
async def get_app_current_version(
    business_app_id: int, env: str | None = None,
) -> dict:
    """读取业务应用当前部署版本（从 CMDB k8s_workload 镜像标签解析）。

    适用场景：变更分析 Agent 对比新旧版本、判断新旧版本差异与回滚目标 TAG。
    限制：依赖应用已关联 k8s_workload 且资源包含镜像 tag；无法解析时 resolved=false。
    """
    async with session_scope() as session:
        return await app_version_service.get_app_current_version(
            session, business_app_id, env,
        )
