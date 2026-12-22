"""CI 验证回调 schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class CiStageCallback(BaseModel):
    """CI 阶段结果回调请求体（X-CI-Token 鉴权，不走用户 JWT）。"""

    status: Literal["running", "passed", "failed", "skipped"]
    report_url: str | None = Field(default=None, max_length=2048)
    summary: str | None = Field(default=None, max_length=4000)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ExecutionRegisterRequest(BaseModel):
    """外部 CI/CD 登记变更执行（发布开始）请求体。"""

    provider: str = Field(
        min_length=1, max_length=32,
        description="jenkins|gitlab_ci|github_actions|argocd|manual|other",
    )
    rollout_mode: Literal["full", "gray"] = Field(
        default="full",
        description="full=全量发布（当前 Jenkins/helm 默认）| gray=灰度（能力保留）",
    )
    external_ref: str = Field(min_length=1, max_length=256, description="流水线/任务 ID")
    external_url: str | None = Field(default=None, max_length=512, description="流水线链接")
    gray_percent: int | None = Field(default=None, ge=0, le=100, description="当前灰度比例")
    summary: str | None = Field(default=None, max_length=4000)
    metadata: dict = Field(default_factory=dict)


class ExecutionEventReport(BaseModel):
    """外部 CI/CD 上报执行阶段/最终结果请求体。"""

    status: Literal["running", "observing", "succeeded", "failed", "rolled_back", "cancelled"]
    gray_percent: int | None = Field(default=None, ge=0, le=100)
    summary: str | None = Field(default=None, max_length=4000)
    report_url: str | None = Field(default=None, max_length=2048)
    metadata: dict = Field(default_factory=dict)


class DiffFileItem(BaseModel):
    """变更文件明细项（可由 CI 上报；file_kind 缺省由路径自动推断）。"""

    file_path: str = Field(min_length=1, max_length=1024)
    file_kind: Literal["config", "code", "schema", "other"] | None = None
    additions: int = Field(default=0, ge=0)
    deletions: int = Field(default=0, ge=0)


class CiDiffReportRequest(BaseModel):
    """CI 上报文件差异（Jenkins git diff --numstat 结果）。"""

    base_ref: str | None = Field(default=None, max_length=128)
    head_ref: str | None = Field(default=None, max_length=128)
    files: list[DiffFileItem] = Field(min_length=1, max_length=2000)
