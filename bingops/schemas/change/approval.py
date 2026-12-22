"""变更审批与紧急事后补录等 schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from bingops.models.change.gate import ChangeApproval
from bingops.models.change.request import ChangeRequest


class ApprovalDecisionRequest(BaseModel):
    """审批决策请求（同意/拒绝共用）。"""

    comment: str | None = Field(default=None, max_length=2000, description="审批意见")


class ChangeApprovalResponse(BaseModel):
    """审批任务响应（含关联变更摘要）。"""

    id: int
    change_id: int
    change_no: str | None = None
    title: str | None = None
    change_status: str | None = None
    approval_type: str
    required_permission: str
    status: str
    requested_by: int | None = None
    decided_by: int | None = None
    comment: str | None = None
    decided_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


def approval_to_response(
    approval: ChangeApproval, change: ChangeRequest | None = None,
) -> dict:
    """ORM 审批任务转响应字典。"""
    return ChangeApprovalResponse(
        id=approval.id,
        change_id=approval.change_id,
        change_no=change.change_no if change is not None else None,
        title=change.title if change is not None else None,
        change_status=change.status if change is not None else None,
        approval_type=approval.approval_type,
        required_permission=approval.required_permission,
        status=approval.status,
        requested_by=approval.requested_by,
        decided_by=approval.decided_by,
        comment=approval.comment,
        decided_at=approval.decided_at,
        created_at=approval.created_at,
        updated_at=approval.updated_at,
    ).model_dump(mode="json")
