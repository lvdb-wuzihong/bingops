"""应用配置管理。

使用 pydantic-settings 从环境变量加载配置，禁止硬编码。
环境变量前缀：BINGOPS_
"""

from __future__ import annotations

from pydantic import model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """应用全局配置。"""

    model_config = {
        "env_prefix": "BINGOPS_", "env_file": ".env",
        "env_file_encoding": "utf-8", "extra": "ignore",
    }

    # 应用
    debug: bool = False
    log_level: str = "INFO"

    # CORS：逗号分隔来源列表；"*" 放开全部（JWT 走 Authorization 头，无需凭据模式）
    cors_origins: str = "*"

    # 任务系统：执行未传 code_ref 时的缺省仓库版本（git tag/branch）；
    # 留空 = 必须显式指定（守住“版本不可移动”快照纪律，见 docs/task-system-design.md §3.4）
    job_default_code_ref: str = ""

    # 任务系统：允许创建/执行的步骤类型白名单（逗号分隔：ansible,shell,script,python,terraform）。
    # 上线顺序保险：runner 尚未支持新 executor 时收紧为 ansible，平台侧即拒绝而不是下发后失败
    job_step_types: str = "ansible,shell,script,python"

    # 日志文件输出：空字符串=不落盘（仅 stdout）；配置后按天轮转+gzip 压缩
    log_dir: str = ""
    log_retention_days: int = 7

    # 数据库
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/bingops"

    # Redis
    redis_url: str = "redis://localhost:6379"
    redis_password: str = ""
    redis_db: int = 0

    # JWT
    secret_key: str = "change-me-in-production"
    access_token_expire_minutes: int = 180
    refresh_token_expire_days: int = 7
    jwt_algorithm: str = "HS256"

    # 登录安全：失败限流（默认 10 分钟窗口内失败 5 次 → 锁定 1 小时）
    login_fail_window_minutes: int = 10
    login_fail_max_attempts: int = 5
    login_lock_minutes: int = 60

    # MFA（TOTP）强制策略：off | admins_only | all
    # admins_only = is_superuser 或 admin 角色；仅作用于本地账密登录，飞书 SSO 不叠加
    mfa_required: str = "off"

    # MFA TOTP secret 加密密钥（Fernet 派生种子）
    # 空 = 回退使用 secret_key（兼容旧部署）；建议独立配置，轮换 JWT 密钥不影响 MFA 数据
    mfa_encryption_key: str = ""
    # 旧加密密钥（仅用于解密）：轮换 mfa_encryption_key 时填入旧值，
    # 已绑用户下次登录成功时自动用新密钥重加密（无感轮换）
    mfa_encryption_key_old: str = ""

    # Kafka
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_consumer_group: str = "bingops-cmdb"
    kafka_k8s_topic_pattern: str = "k8s-events-{cluster_id}"
    kafka_cloud_topic_pattern: str = "cloud-sync-{provider}"
    kafka_enabled: bool = False

    # 告警事件闭环（docs/monitoring-design.md）
    # webhook 机器对机器鉴权（X-Agent-Token）；空 = 拒绝全部回报（fail closed）
    alert_agent_token: str = ""
    # 告警自动开单的系统操作者用户 ID；0 = 未配置，只记事件不开单
    alert_operator_id: int = 0
    # 告警↔工单联动总闸（默认关闭：告警只落事件与状态机，不创建/流转任何工单；
    # 开启后仍受规则级 notify_enabled 细粒度控制）
    alert_ticket_enabled: bool = False

    # 工单飞书通知（应用机器人私聊，复用 FeishuSettings 的应用凭据）
    # 总闸（默认关闭）；需飞书应用开通「机器人」能力 + im:message:send_as_bot 权限
    ticket_notify_enabled: bool = False
    # 前端工单详情页基址（如 https://bingops.example.com/tickets）；非空时通知卡片带「查看工单」跳转按钮
    ticket_notify_web_base_url: str = ""

    # 工单附件（OSS 私有桶 + 平台代理下载）
    # 总闸默认关闭：未配置 OSS 时附件端点直接 503 而非静默失败
    ticket_attachment_enabled: bool = False
    oss_endpoint: str = ""          # 如 oss-cn-hangzhou.aliyuncs.com（不带 scheme）
    oss_bucket: str = ""
    # 平台自身出站凭据（RAM 子账号，仅该桶 PutObject/GetObject/DeleteObject），
    # 与业务密钥分层：业务密钥走 Vault 引用，平台自身集成凭据走环境变量（同飞书 app_secret）
    oss_access_key_id: str = ""
    oss_access_key_secret: str = ""
    oss_attachment_prefix: str = "ticket-attachments"
    ticket_attachment_max_mb: int = 20

    # ── 变更管理模块（docs/change-management-design.md）─────────────────────
    # CI 验证回调 Token（X-CI-Token）；空 = 拒绝全部回调（fail-closed）
    change_ci_callback_token: str = ""
    # AI 分析回写 Token（X-Agent-Token）；空 = 拒绝全部回写（fail-closed）
    change_agent_token: str = ""
    # 确认后是否仍要求 CI 四阶段验证（当前 Jenkins 无法产出四阶段回调，默认 false：
    # 确认后直接进入 pending_gate/门禁；后续 pipeline 补齐验证后再开启）
    change_verification_enabled: bool = False
    # 外部 Git Diff 服务（POST {url} {repo_url, base_ref, head_ref} → {files:[...]}）；
    # 空 = 仅使用 CI 通过 /ci/changes/{id}/files 上报的文件明细
    change_git_diff_service_url: str = ""
    change_git_diff_service_token: str = ""
    # 飞书通知总闸（默认 false，fail-safe）与前端变更详情页基址
    change_notify_enabled: bool = False
    change_notify_web_base_url: str = ""
    # 分级/门禁默认参数
    change_freeze_threshold: float = 0.20
    change_conservative_threshold: float = 0.50
    change_conservative_start_gray: int = 5
    change_conservative_observe_multiplier: int = 2
    change_consecutive_failure_threshold: int = 2
    change_incident_pause_minutes: int = 60
    change_daily_unfreeze_quota: int = 5
    change_line_upgrade_threshold: int = 500
    change_gray_standard: str = "10,30,100"
    change_gray_normal: str = "5,10,30,100"
    change_gray_emergency: str = "50,100"
    change_emergency_observe_secs: int = 60
    change_default_observe_secs: int = 300
    # Provider（Phase 1 默认 mock；prometheus 为 Phase 3 占位，未实现时门禁降级人工审批）
    change_budget_provider: str = "mock"
    # Mock 预算配置 JSON 对象：{app_id: {consumed_downtime_minutes,
    # last_incident_at, consecutive_failed_changes}}
    change_mock_budget_json: str = ""

    # Agent 编排层桥接（飞书事件唯一入口在平台，命中分流的消息转发编排层；
    # 拓扑见编排层 docs/project-charter.md §1.1）
    agent_callback_url: str = ""    # 编排层接收端点；空 = 不转发（兼容现状）
    agent_callback_token: str = ""  # 机器对机器鉴权（X-Agent-Token 头）；空 = 不携带

    # MCP（AI agent 数据面，设计见 docs/ai-agent-mcp-design.md）
    mcp_enabled: bool = False        # 挂载 /mcp 端点（streamable-http，无状态模式）
    mcp_write_enabled: bool = False  # 写工具总开关（默认关闭，见 mcp/tools/writes.py）
    mcp_agent_user_id: int = 0       # agent 系统账号（写工具操作者；0 = 未配置）
    # DNS rebinding 防护（SDK 层 Host 校验）：生产必须把实际域名/服务名加进 allowed_hosts
    mcp_dns_rebinding_protection: bool = True
    mcp_allowed_hosts: str = "localhost:*,127.0.0.1:*,[::1]:*"  # 逗号分隔，支持 :* 端口通配
    mcp_allowed_origins: str = ""  # 逗号分隔（仅浏览器类客户端携带 Origin 时校验；agent 可留空）
    # send_feishu_message 写工具的群目标白名单（逗号分隔 chat_id；空 = 允许任意群）
    mcp_feishu_allowed_chats: str = ""

    @model_validator(mode="after")
    def _validate_change_settings(self) -> Settings:
        """校验变更门禁默认参数（docs/change-management-design.md §14）。"""
        if not (0 < self.change_freeze_threshold < self.change_conservative_threshold < 1):
            raise ValueError(
                "require 0 < change_freeze_threshold < change_conservative_threshold < 1"
            )
        for field_name in (
            "change_gray_standard", "change_gray_normal", "change_gray_emergency",
        ):
            raw = getattr(self, field_name)
            try:
                values = [int(v.strip()) for v in raw.split(",") if v.strip()]
            except ValueError as exc:
                raise ValueError(f"{field_name} must be comma-separated integers") from exc
            if (
                not values
                or values[-1] != 100
                or any(v <= 0 or v > 100 for v in values)
                or any(values[i] >= values[i + 1] for i in range(len(values) - 1))
            ):
                raise ValueError(
                    f"{field_name} must be strictly increasing ints in (0,100] ending with 100"
                )
        if not (1 <= self.change_conservative_start_gray <= 100):
            raise ValueError("change_conservative_start_gray must be in [1, 100]")
        if self.change_conservative_observe_multiplier < 1:
            raise ValueError("change_conservative_observe_multiplier must be >= 1")
        if self.change_consecutive_failure_threshold < 1:
            raise ValueError("change_consecutive_failure_threshold must be >= 1")
        if self.change_incident_pause_minutes <= 0:
            raise ValueError("change_incident_pause_minutes must be positive")
        if self.change_daily_unfreeze_quota < 0:
            raise ValueError("change_daily_unfreeze_quota must be non-negative")
        if self.change_line_upgrade_threshold <= 0:
            raise ValueError("change_line_upgrade_threshold must be positive")
        if self.change_emergency_observe_secs <= 0 or self.change_default_observe_secs <= 0:
            raise ValueError("change observe durations must be positive")
        if self.change_budget_provider not in ("mock", "prometheus"):
            raise ValueError("change_budget_provider must be 'mock' or 'prometheus'")
        return self


class FeishuSettings(BaseSettings):
    """飞书 SSO 配置。"""

    model_config = {
        "env_prefix": "BINGOPS_FEISHU_", "env_file": ".env",
        "env_file_encoding": "utf-8", "extra": "ignore",
    }

    app_id: str = ""
    app_secret: str = ""
    redirect_uri: str = ""

    # 事件回调安全凭据（开发者后台「事件与回调 → 加密策略」获取）
    # 不配置则拒绝全部飞书回调（fail-closed）
    event_encrypt_key: str = ""
    event_verification_token: str = ""

    # 飞书 OAuth2 端点（固定值）
    authorize_url: str = "https://open.feishu.cn/open-apis/authen/v1/authorize"
    app_token_url: str = "https://open.feishu.cn/open-apis/auth/v3/app_access_token/internal"
    user_token_url: str = "https://open.feishu.cn/open-apis/authen/v1/oidc/access_token"
    user_info_url: str = "https://open.feishu.cn/open-apis/authen/v1/user_info"


settings = Settings()
feishu_settings = FeishuSettings()
