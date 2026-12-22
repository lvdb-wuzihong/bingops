# 变更管理模块（Change Management）设计文档

> 状态：Phase 1a–1c 控制面后端 + 外部 CI/CD 执行回调 + 轻量接单/AI 确认前中间态已实现（迁移 v41/v42；当前 Jenkins 仅全量发布，灰度能力保留；前端与 Phase 3 待做） | 日期：2026-12-22 | 维护者：BingOps
>
> 关联文档：`docs/ticket-system.md`、`docs/sql-change-design.md`、`docs/task-system-design.md`、`docs/ai-agent-mcp-design.md`、`docs/monitoring-design.md`、`docs/cmdb-design.md`
>
> 参考实现：DeltaHub Phase 0 / 1a 的 Go 领域模型、状态机与自动分级引擎，仅作为规则规格与实现参考，不再作为独立运行服务。

---

## 1. 背景与定位

### 1.1 背景

BingOps 当前已有工单系统、审批、封禁窗口（`change_freezes`）、SQL 变更工单（sqlglot 校验 + `sql_hash` 锁定）、任务执行（runbook/job/runner + Kafka）、CMDB（业务应用/资源/拓扑）、告警事件与规则、飞书登录/通知、RBAC、MCP 数据面。

但这些能力中，与“生产变更治理”强相关的部分目前散落在工单体系中：

- `tickets` 表同时承载通用工单、`change`、`incident`、SQL 变更、执行参数、目标资源等，字段与分支不断叠加；
- 工单状态机（`open → in_progress → resolved → closed`）适合协作流转，不适合表达“验证 → 门禁裁决 → 审批/冻结 → 灰度 → 观测 → 回滚”；
- 缺少自动分级、错误预算门禁、解冻配额、灰度编排、SLO 实时检查与自动回滚等变更控制能力。

### 1.2 定位

在 BingOps 内新增独立的 **change 领域模块**，作为生产变更治理与发布控制面：

- **领域分开、工程不分裂**：与工单拆为两个领域模块，但仍在同一仓库、同一 FastAPI 进程、同一 PostgreSQL 中实现，不做微服务拆分、不新建第二个平台。
- **单一状态源**：变更全生命周期归 `change_requests`；发布执行由**外部 CI/CD 流水线**承载，通过机器回调登记 execution 与灰度/结果进度，模块**不绑定 runner/job_service**，不再生成 change 工单走第二套审批。
- **门禁确定性优先**：自动分级、错误预算计算、门禁裁决、冻结/解冻配额全部由确定性规则实现；AI 仅做影响分析建议与风险摘要。
- **复用平台内核**：用户/RBAC、CMDB 业务应用与资源、告警事件、飞书通知、OSS、统一响应/异常/日志全部复用现有能力。

### 1.3 职责边界

| 能力 | 归属 | 说明 |
|---|---|---|
| 变更单、状态机、事件时间线 | change 模块 | 本模块核心 |
| 自动分级、错误预算、门禁决策 | change 模块 | 纯规则模块 + 快照留痕 |
| 变更影响对象（权威解析） | change 模块 + CMDB | `impact_resolver` + CMDB 拓扑 |
| 变更分析 AI Agent | 外部 Agent 编排层 + BingOps MCP | 平台不引入 LLM 依赖，结果只作建议 |
| 冻结窗口（`change_freezes`） | change 模块（表不变） | 工单旧路由与 `job_service` 门控保留兼容 |
| SQL 数据库变更（校验/审批/预检/执行/回滚产物） | sql_change 模块（独立同级模块） | 见 `docs/sql-change-design.md`；不并入 `change_requests`；SQL 回滚不走应用发布 CI/CD |
| 配置变更（Nacos 配置文件，未来可能迁 KMS） | 配置中心（Nacos/KMS） | 不在 change 模块接管回滚；仅可记录为变更内容/影响，不要求填写回滚命令 |
| 日常申请、故障上报、告警自动工单 | ticket 模块 | 通过关联表与变更协作 |
| 用户、RBAC、飞书登录/通知 | 平台内核 | 复用 |
| 业务应用、资源、拓扑、标签 | CMDB | 复用；不再新建 `services` 表 |
| 应用版本发布执行（部署/灰度/回滚，按 TAG） | 外部 CI/CD 流水线（Jenkins/GitLab CI/GitHub Actions 等） | 变更模块只提供门禁预检与执行进度回调契约；不重造执行器，也不绑定 runner；应用版本回滚 = 重新发布旧 TAG 走同一流水线 |
| 告警、P1 活跃事件 | alerts 模块 | 紧急变更判定与门禁暂停依据 |

---

## 2. 设计原则与关键决策

| # | 决策 | 被否决方案与原因 |
|---|---|---|
| 1 | 变更与工单分域，但保持模块化单体 | 否决“继续往 tickets 塞字段”（复杂度失控）；否决“独立微服务/独立仓库”（单人维护成本高、双 auth/CMDB/告警同步） |
| 2 | 影响对象权威来源为确定性 `impact_resolver` + CMDB 图谱 | 否决“AI 直接给影响范围”：会影响分级、预算、审批、冻结、审计，LLM 漏报/幻觉不可接受；AI 只写 `suggested`，人工确认后才参与门禁 |
| 3 | 工单/变更单一状态源，不双审批 | 否决“变更通过后再建执行工单”：审批两遍、状态不一致、审计断链 |
| 4 | 影响对象使用 CMDB 业务应用/资源 ID | 不再像 DeltaHub 自建 `services` 表；SLO 挂在 `cmdb_business_apps` 上 |
| 5 | 权限使用 BingOps RBAC 权限码（`change:*`） | 不硬编码新的全局角色名；任意拥有对应权限码的用户可单级或签，禁止自批（超管除外） |
| 6 | 平台不引入 LLM 依赖 | 延续 `docs/ai-agent-mcp-design.md`：外部编排层通过 MCP 读数据，通过分析回写接口提交结构化建议 |
| 7 | 执行归属外部 CI/CD 流水线，平台不实现部署执行器 | 否决“用 runner 作为变更执行方式”：用户未指定此路线，且 runner 单步/无灰度/无回滚；BingOps 作为 CI/CD 的 gate 阶段与回调控制面；当前 Jenkins 仅能全量发布（`rollout_mode=full`，不消费 `gray_scale`/`observe_secs`），灰度阶梯/观察时长作为能力保留，待未来部署架构支持灰度执行器后以 `rollout_mode=gray` 启用 |
| 8 | 现有资产渐进迁移 | `change_freezes` 归入变更域但表/旧接口保留；历史 `ticket_type=change` 工单只读保留；SQL 数据库变更拆为独立同级 `sql_change` 模块（`docs/sql-change-design.md`），本模块不承载 SQL 变更，不双轨审批 |

---

## 3. 模块结构与目录规划

沿用 BingOps 的 API → Service → Repository → Model 分层与 `BaseMixin` 约定（标准业务表含 `id/created_at/updated_at`，不可变表仅 `created_at`，关联表使用联合/独立主键）。

```text
bingops/
├── models/change/
│   ├── request.py        # ChangeRequest, ChangeFile, ChangeImpactTarget, ChangeTicketLink
│   ├── verification.py   # VerificationStage
│   ├── execution.py      # ChangeExecution, ChangeExecutionEvent（外部 CI/CD 回调，不绑定 job_executions）
│   ├── gate.py           # SLOConfig, ChangeGateDecision, ChangeApproval
│   ├── event.py          # ChangeEvent, QuotaUsage
│   └── analysis.py       # ChangeAnalysis
├── schemas/change/
├── repositories/change/
├── services/change/
│   ├── grading.py        # 自动分级（纯函数，可单测）
│   ├── budget.py         # 错误预算计算（按不可用时长）
│   ├── gate.py           # 门禁决策（纯函数，可单测）
│   ├── impact_resolver.py# 确定性影响对象解析 + CMDB 图谱
│   ├── request_service.py
│   ├── verification_service.py
│   ├── execution_service.py # 外部 CI/CD 执行登记/阶段/终态回调
│   ├── app_version_service.py # 从 CMDB k8s_workload 镜像 tag 读取应用当前版本
│   ├── diff_service.py   # 文件差异同步（外部 Git Diff 服务）/ CI 文件上报
│   ├── approval_service.py
│   ├── quota_service.py
│   ├── analysis_service.py
│   ├── freeze_service.py # change_freezes（原 change_freeze_service 迁入/封装）
│   └── providers/        # budget / incident / notifier 等接口与 Mock 实现
├── api/v1/change/        # changes.py, change_approvals.py, change_slos.py, change_freezes.py, ci_callbacks.py, agent_analyses.py
└── tasks/change/         # 配额放行等定时任务
```

新配置统一加在 `core/config.py` 的 `Settings`（前缀 `BINGOPS_`），环境变量同步补充到 `.env.example`；迁移文件为 `sql/migrations/v41_change_module.sql`（已完成）与 `sql/migrations/v42_change_intake.sql`（轻量接单增强：主应用/旧版本字段，已完成），v43 预留给 SQL 变更模块 `docs/sql-change-design.md`，并在 `sql/schema.sql` 与 `scripts/init_data.py` 同步权限种子。

---

## 4. 数据模型

主键统一沿用平台 `BIGSERIAL` 风格（不使用 UUID）。变更单号格式 `CHG-{id:08d}`，沿用工单 `TK-{id:08d}` 的“flush 取主键后回填”做法。

### 4.1 change_requests（变更单主表，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_no | VARCHAR(32) UNIQUE | 变更单号 `CHG-{id:08d}` |
| title | VARCHAR(256) | 标题，必填 |
| description | TEXT | 描述 |
| source | VARCHAR(16) | `api` \| `ci`，默认 `api` |
| declared_type | VARCHAR(16) | 提交人声明：`standard` \| `normal` \| `emergency` |
| determined_type | VARCHAR(16) | 系统判定级别 |
| fix_kind | VARCHAR(16) | `bugfix` \| `feature` \| `other`，默认 `other` |
| emergency_justification | TEXT | 紧急变更说明 |
| risk_level | VARCHAR(16) | `low` \| `medium` \| `high`，默认 `low` |
| creator_id | BIGINT → users | 提交人/负责人 |
| rollback_cmd | TEXT | 回滚方案/命令（可空，兼容保留）。应用版本发布回滚通过重新发布旧 TAG 走同一 CI/CD 流水线，不要求填写；SQL 回滚由 `sql_change` 模块单独处理，配置变更由 Nacos/KMS 管理 |
| primary_business_app_id | BIGINT | 主应用 ID（轻量提交起点；可空，服务层校验存在性） |
| code_ref | VARCHAR(128) | 目标版本（新 TAG，git tag/commit），默认空 |
| previous_code_ref | VARCHAR(128) | 基线版本（旧 TAG）；轻量提交时从 CMDB `k8s_workload.fields.images` 自动带出，可手工覆盖/为空 |
| external_url | VARCHAR(512) | CI pipeline / MR 链接，默认空 |
| gray_scale | JSONB | 当前灰度阶梯（int 数组），默认 `[]` |
| observe_secs | INT | 每步观察时长（秒），默认 0 |
| high_priority | BOOLEAN | 是否高优先级（排队插队需审批），默认 false |
| status | VARCHAR(32) | 状态，见 §5 |
| status_reason | TEXT | 最近一次状态原因 |
| requires_approval | BOOLEAN | 是否需人工审批（分级/门禁结果） |
| grading_snapshot | JSONB | 自动分级结果快照（reasons/triggers/threshold） |
| approved_at / frozen_at | TIMESTAMPTZ | 放行/冻结时间 |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

索引：`(status)`、`(creator_id)`、`(created_at DESC)`、`(determined_type)`。

### 4.2 change_files（文件变更明细，不可变，仅 created_at）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| file_path | TEXT | 文件路径 |
| file_kind | VARCHAR(16) | `config` \| `code` \| `schema` \| `other` |
| additions / deletions | INT | 增删行数，CHECK >= 0 |
| created_at | TIMESTAMPTZ | 创建时间 |

索引：`(change_id)`。

### 4.3 change_impact_targets（影响对象，BaseMixin）

用于统一管理“变更影响哪些业务应用/资源”，区分来源与确认状态。

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| target_type | VARCHAR(16) | `business_app` \| `resource` |
| target_id | BIGINT | CMDB `cmdb_business_apps.id` 或 `cmdb_resources.id`（服务层校验存在性） |
| source | VARCHAR(16) | `ci` \| `user` \| `rule` \| `cmdb_topology` \| `ai_agent` |
| status | VARCHAR(16) | `confirmed` \| `suggested` \| `rejected`，默认 `suggested` |
| confidence | VARCHAR(8) | `high` \| `medium` \| `low`（AI/拓扑来源使用，可空） |
| evidence | JSONB | 证据：文件路径、repo_url、拓扑路径、AI 理由等 |
| confirmed_by | BIGINT → users SET NULL | 确认人 |
| confirmed_at | TIMESTAMPTZ | 确认时间 |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

约束：`UNIQUE(change_id, target_type, target_id)` 去重；索引 `(change_id, status)`。
门禁、预算、冻结只读取 `status='confirmed'` 的行；`suggested` 仅展示与告警提示。

### 4.4 verification_stages（验证阶段，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| stage | VARCHAR(32) | `static_analysis` \| `unit_test` \| `integration_test` \| `security_scan` |
| status | VARCHAR(16) | `pending` \| `running` \| `passed` \| `failed` \| `skipped` |
| required | BOOLEAN | 是否必需，默认 true |
| report_url / summary | TEXT | 报告地址与摘要 |
| started_at / finished_at | TIMESTAMPTZ | 起止时间 |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

约束：`UNIQUE(change_id, stage)`。

### 4.5 change_gate_decisions（门禁决策快照，不可变，仅 created_at）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| decision_type | VARCHAR(32) | `initial` \| `recheck` \| `unfreeze` \| `quota_release` |
| approved | BOOLEAN | 是否放行 |
| reason | TEXT | 决策说明 |
| gray_scale | JSONB | 调整后的灰度阶梯 |
| observe_secs | INT | 调整后的观察时长 |
| require_approval | BOOLEAN | 是否需人工审批 |
| budget_snapshot | JSONB | 各业务应用预算快照及最差值 |
| rules_triggered | JSONB | 命中的规则码列表 |
| created_at | TIMESTAMPTZ | 决策时间 |

索引：`(change_id, created_at DESC)`。

### 4.6 change_approvals（角色化单级审批，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| approval_type | VARCHAR(32) | `high_risk` \| `unfreeze` \| `priority_jump` \| `emergency_retro` |
| required_permission | VARCHAR(64) | 所需权限码：`change:approve` / `change:unfreeze` / `change:priority_jump` / `change:retro` |
| status | VARCHAR(16) | `pending` \| `approved` \| `rejected` \| `cancelled` |
| requested_by | BIGINT → users SET NULL | 发起人（系统自动创建时为空或系统账号） |
| decided_by | BIGINT → users SET NULL | 审批人 |
| comment | TEXT | 审批意见 |
| created_at / updated_at / decided_at | TIMESTAMPTZ | 时间戳 |

约束：部分唯一索引 `UNIQUE(change_id, approval_type) WHERE status='pending'`，防止重复挂起审批。

### 4.7 change_events（时间线，不可变，仅 created_at）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| actor_type | VARCHAR(16) | `user` \| `system` \| `ci` |
| actor_id | BIGINT → users SET NULL | 操作者 ID（system/ci 可为空） |
| action | VARCHAR(64) | 事件动作，如 `created`、`status_changed`、`stage_passed`、`gate_decided` |
| from_status / to_status | VARCHAR(32) | 状态变更前后值 |
| payload | JSONB | 事件附加数据 |
| created_at | TIMESTAMPTZ | 创建时间 |

索引：`(change_id, created_at)`。

### 4.8 slo_configs（SLO 配置，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| business_app_id | BIGINT → cmdb_business_apps CASCADE | 对应业务应用 |
| target | NUMERIC(6,5) | SLO 目标，如 0.99900，CHECK (0,1) |
| window_type | VARCHAR(32) | `calendar_month`（默认）\| `rolling_30d` |
| measurement | VARCHAR(32) | `downtime_minutes`（一期唯一口径） |
| query_config | JSONB | 未来指标源查询配置，默认 `{}` |
| enabled | BOOLEAN | 是否启用，默认 true |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

约束：部分唯一索引 `UNIQUE(business_app_id) WHERE enabled`。

### 4.9 quota_usages（按日配额使用，不可变，仅 created_at）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| quota_key | VARCHAR(64) | 配额键，如 `unfreeze_release` |
| usage_date | DATE | 日期（UTC） |
| change_id | BIGINT → change_requests CASCADE | 被放行的变更 |
| created_at | TIMESTAMPTZ | 创建时间 |

约束：`UNIQUE(quota_key, usage_date, change_id)`；索引 `(quota_key, usage_date)`。

### 4.10 change_analyses（AI 分析记录，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| analysis_type | VARCHAR(32) | `impact_suggestion` \| `risk_precheck` \| `retro_related` |
| status | VARCHAR(16) | `pending` \| `succeeded` \| `failed` |
| result | JSONB | 结构化分析结果（风险摘要/检查清单/建议/候选对象） |
| model_name / prompt_version | VARCHAR(128) | 模型与提示词版本，用于审计 |
| error_message | TEXT | 失败原因 |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

### 4.11 change_ticket_links / change_executions / change_execution_events

`change_ticket_links`（不可变，仅 created_at）：

```text
change_ticket_links
- id BIGSERIAL PK
- change_id BIGINT -> change_requests(id) ON DELETE CASCADE
- ticket_id BIGINT -> tickets(id) ON DELETE CASCADE
- relation_type VARCHAR(32)  # incident | ops_request | rollback | related
- created_at TIMESTAMPTZ
- UNIQUE(change_id, ticket_id, relation_type)
```

`change_executions`（BaseMixin，外部 CI/CD 执行记录，**不绑定 job_executions**）：

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → change_requests CASCADE | 所属变更 |
| provider | VARCHAR(32) | `jenkins` \| `gitlab_ci` \| `github_actions` \| `argocd` \| `manual` \| `other` |
| rollout_mode | VARCHAR(16) | `full`（全量发布，当前 Jenkins/helm 默认）\| `gray`（灰度，能力保留，待未来执行器） |
| external_ref | VARCHAR(256) | 外部流水线/任务 ID（同变更同 provider 幂等） |
| external_url | VARCHAR(512) | 流水线链接 |
| status | VARCHAR(16) | `running` \| `observing` \| `succeeded` \| `failed` \| `rolled_back` \| `cancelled` |
| gray_percent | INT | 当前灰度比例（可空） |
| summary | TEXT | 最近一次上报摘要 |
| metadata | JSONB | 扩展元数据，默认 `{}` |
| started_at / finished_at | TIMESTAMPTZ | 起止时间 |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

`change_execution_events`（不可变，仅 created_at）：

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| execution_id | BIGINT → change_executions CASCADE | 所属执行 |
| status | VARCHAR(16) | 上报状态（同上） |
| gray_percent | INT | 上报时的灰度比例 |
| summary / report_url | TEXT / VARCHAR(512) | 摘要与报告链接 |
| payload | JSONB | 上报附加数据 |
| created_at | TIMESTAMPTZ | 时间 |

### 4.12 复用现有表

- `change_freezes`：表结构不变，语义归属变更域；旧 API 保留兼容。
- `job_executions / jobs/runner`：**与 change 执行解耦**，不新增列、不建外键、不调用 `job_service`；任务系统仅保留反向的封禁窗口门控（下发任务时读 `change_freezes`）。
- `cmdb_business_apps` / `cmdb_resources` / `cmdb_resource_tags`：影响对象与关键度依据。业务应用是否核心链路：`cmdb_business_apps.labels->>'critical' == 'true'`（可扩展）。
- `tickets`：不新增变更字段；历史 `ticket_type='change'` 工单保留只读。

---

## 5. 状态机

### 5.1 状态清单

| 阶段 | 状态 | 说明 |
|---|---|---|
| Phase 1 | `created` | 已创建，初始化验证阶段（存量兼容） |
| 接单流程 | `collecting` | 已提交基础信息，采集文件变更/CMDB 依赖/AI 分析中 |
| 接单流程 | `pending_confirmation` | 待申请人确认文件变更与影响范围（可继续同步 diff / 等 AI 回写） |
| Phase 1 | `verifying` | 等待/进行 CI 验证回调（`BINGOPS_CHANGE_VERIFICATION_ENABLED=true` 时） |
| Phase 1 | `verification_failed` | 验证失败（终态） |
| Phase 1 | `pending_gate` | 验证通过，等待门禁裁决 |
| Phase 1 | `pending_approval` | 待人工审批（高风险/解冻特批/插队） |
| Phase 1 | `frozen` | 预算耗尽或故障暂停，已冻结 |
| Phase 1 | `queued` | 预算恢复后进入解冻配额队列 |
| Phase 1 | `approved` | 门禁放行（等待外部 CI/CD 登记执行进入 `executing`/`graying`；未接执行器时可视为终态） |
| Phase 1 | `rejected` | 被拒绝（终态） |
| Phase 1 | `cancelled` | 已取消（终态） |
| 外部执行回调 | `executing` | 全量发布执行中（当前 Jenkins/helm 路径，`rollout_mode=full` 登记进入） |
| 灰度能力保留 | `graying` | 灰度执行中（`rollout_mode=gray` 时启用；当前部署架构不支持） |
| 灰度能力保留 | `observing` | 当前灰度步骤观察期（同上） |
| 外部执行回调 | `succeeded` | 全量发布成功（终态，外部上报） |
| 外部执行回调 | `rolled_back` | 已回滚（终态，外部上报；当前 Jenkins 无自动回滚，正常不会上报） |
| 外部执行回调 | `failed` | 发布/回滚失败（终态，外部上报） |

### 5.2 迁移矩阵（服务层强校验，非法迁移返回 ValidationError）

| 当前状态 | 允许迁移到 | 触发 |
|---|---|---|
| created | collecting、verifying、cancelled | 轻量建单进入 collecting；存量/开关路径可进 verifying；取消 |
| collecting | pending_confirmation、cancelled | 确定性采集（版本/影响对象/依赖建议）完成后进入待确认；取消 |
| pending_confirmation | verifying、pending_gate、cancelled | `POST /changes/{id}/confirm`：重新分级；验证开关开→verifying，关→pending_gate 并立即门禁裁决；取消 |
| verifying | pending_gate、verification_failed、cancelled | 必需阶段全部 passed → pending_gate；任一必需阶段 failed → verification_failed；取消 |
| verification_failed | （终态） | — |
| pending_gate | pending_approval、approved、frozen、rejected、cancelled | 门禁裁决结果 |
| pending_approval | approved、rejected、frozen、queued、cancelled | high_risk 通过→approved/拒绝→rejected；unfreeze 通过→approved/拒绝→frozen；priority_jump 通过→approved/拒绝→queued；取消 |
| frozen | queued、pending_approval、cancelled | 冻结条件解除→queued；申请解冻特批→pending_approval；取消 |
| queued | approved、frozen、pending_approval、cancelled | 配额放行→approved；预算再次不足/故障→frozen；高优先级申请插队→pending_approval；取消 |
| approved | executing、graying | 外部 CI/CD 登记执行：`rollout_mode=full`（默认，当前 Jenkins）→ `executing`；`rollout_mode=gray`（能力保留）→ `graying` |
| executing | succeeded、rolled_back、failed、cancelled | 外部全量发布终态回调（`observing/graying` 仅 gray 模式允许） |
| graying | observing、succeeded、rolled_back、failed、cancelled | 灰度能力保留：外部灰度执行器上报（当前 Jenkins 不使用） |
| observing | graying、succeeded、rolled_back、failed、cancelled | 灰度能力保留：外部回调（当前 Jenkins 不使用） |
| succeeded / rolled_back / failed / rejected / cancelled | （终态） | — |

约定：

- 每次状态迁移在同一事务内写入 `change_events`；受并发竞争的状态（审批、配额放行、取消）使用 `SELECT ... FOR UPDATE` 行锁。
- 进入 `frozen` 时写入 `frozen_at`；解除冻结后清空或保留历史（以事件为准）。
- 取消变更时把该变更所有 `pending` 状态的 `change_approvals` 置为 `cancelled`。

---

## 6. 自动分级规则

纯函数模块 `services/change/grading.py`，输入文件列表、受影响业务应用及关键度、`declared_type`、`fix_kind`、是否存在活跃 P1+ 告警。

### 6.1 规则

| 规则 | 结果 |
|---|---|
| 基础判定：有文件且全部为 `config` | `Standard`，风险 `low` |
| 未提供文件信息 | 保守判 `Normal`，风险 `low` |
| 包含代码文件（`code`） | 至少 `Normal`，风险 `medium` |
| 包含数据库 schema 文件（`schema`） | `Normal`、风险 `high`、`requires_approval=true`（显式审批） |
| 任一单文件 `additions + deletions > 500`（阈值可配，按单文件判断） | 至少 `Normal`，风险 `medium` |
| 包含非配置类文件（`other`） | 至少 `Normal` |
| 涉及核心链路业务应用（`labels.critical == true`） | 至少 `Normal`，风险 `high` |
| 声明为 `Normal` 但自动结果为 `Standard` | 保持 `Normal`（不可降级） |
| 声明为 `Standard` 但自动结果为 `Normal` 及以上 | 按自动结果（不允许人工降级） |
| 声明为 `Emergency` | 仅当同时满足：`fix_kind == bugfix` 且受影响范围存在活跃 P1 及以上告警 → 判定 `Emergency`、`requires_approval=false`（走紧急事后补录）；否则降级为 `Normal` |

说明：

- 风险等级只升不降（low < medium < high）。
- `requires_approval` 进入门禁决策：即使预算充足，分级标记需审批（如 schema）也需走 `high_risk` 审批；风险等级为 `high`（含核心链路应用）时同样置为 `requires_approval=true`（高风险需审批，标准/保守模式一致）。
- 分级结果及原因写入 `grading_snapshot`，并在 `change_events` 留痕。

### 6.2 紧急变更防滥用

- 紧急变更不是提交人说了算：必须由系统通过 `IncidentProvider` 校验活跃 P1+ 告警、并核对 `fix_kind=bugfix`；
- 通过后门禁直接放行，灰度 `[50, 100]`、观察 `60s`，不阻塞审批，同时自动创建 `emergency_retro` 审批任务（`required_permission=change:retro`），事后补录；补录通过/拒绝仅记录审计，不回滚已放行变更；
- 不满足条件自动降级为 `Normal`，不得再次以紧急通道跳过验证。

---

## 7. 错误预算与门禁决策

### 7.1 错误预算（按不可用时长，文章口径）

- 配置粒度：业务应用（`slo_configs.business_app_id`），默认 `target=0.999`、自然月窗口。
- 计算公式：

```text
窗口总分钟数 = calendar_month: 当月天数 × 1440；rolling_30d: 30 × 1440 = 43200
允许不可用分钟数 = 窗口总分钟数 × (1 - target)
已消耗不可用分钟数 = BudgetProvider 返回
剩余比例 = clamp((允许不可用 - 已消耗) / 允许不可用, 0, 1)
```

示例：99.9% 自然月 30 天，允许不可用 43.2 分钟；已消耗 25 分钟 → 剩余 `(43.2 - 25) / 43.2 = 42.1%`，处于 20%~50% 保守区间。

- 数据来源 `BudgetProvider` 返回每个业务应用：`consumed_downtime_minutes`、`last_incident_at`、`consecutive_failed_changes`。
- 多个受影响业务应用取**最差剩余比例**（最小值）作为本次变更的预算判定依据；无启用 SLO 配置的应用视为不参与预算约束（剩余按 1.0，记 `no_slo_config` 规则）。
- 资源类型影响对象通过 CMDB 标签（tag `app`）映射到所属业务应用后参与预算评估。
- Phase 1 用 Mock/配置 Provider（可手工设定各应用指标），真实 Prometheus/VM 适配放到 Phase 3；指标源不可用时门禁降级为人工审批（fail-open，不阻塞发布）。

### 7.2 门禁决策规则

纯函数模块 `services/change/gate.py`，输入变更单（类型、风险、是否需审批、灰度策略）与各业务应用预算状态，输出决策。

| 顺序 | 规则 | 输出 |
|---|---|---|
| 1 | `determined_type == emergency`（已通过系统判定） | `approved=true`，灰度 `[50,100]`，观察 `60s`，`require_approval=false`，`rules_triggered += emergency_fast_path`；放行后创建 `emergency_retro` 审批 |
| 2 | 最近 `60min` 内已有故障（`last_incident_at` 距今 < 1 小时） | `approved=false`，状态 `frozen`，原因“最近 1 小时内有故障，变更暂停”，`rules_triggered += incident_pause` |
| 3 | 最差剩余预算 `< 20%` | `approved=false`，状态 `frozen`，原因“错误预算耗尽，变更已冻结”，`require_approval=true`（可申请解冻特批），`rules_triggered += budget_freeze` |
| 4 | 剩余预算 `20% ~ 50%`（保守模式） | `approved=true`；灰度从 5% 起步并去重升序（`adjust_gray_scale(orig, 5)`），观察时长 ×2；若 `risk_level == high` 或分级 `requires_approval` → `require_approval=true`；`rules_triggered += conservative_gray` |
| 5 | 剩余预算 `>= 50%`（标准模式） | 按级别默认灰度：Standard `[10,30,100]`、Normal `[5,10,30,100]`，观察默认 `300s`；若分级 `requires_approval`（如 schema）→ `require_approval=true`；`rules_triggered += standard_gray` |
| 6 | 连续变更失败次数 `>= 2` | 在决策结果上强制降级灰度：从 5% 起步并去重，观察时长 ×2；`rules_triggered += consecutive_failure_downgrade` |
| 7 | 需人工审批 | 状态进入 `pending_approval`，创建 `high_risk` 审批任务（`required_permission=change:approve`） |
| 8 | 无需审批且放行 | 状态进入 `approved`，`approved_at=now()` |

补充约定：

- 规则 2~3 互斥先后按上表顺序执行，输出单一决策并落 `change_gate_decisions` 快照（不可变）。
- `adjust_gray_scale(original, min_start)`：结果以 `min_start` 开头，后接 `original` 中 `> min_start` 且 `<=100` 的项，确保以 100 结尾；若原阶梯为空则用 `[min_start, min_start*2, 50, 100]`。
- 门禁决策类型：初次自动裁决 `initial`；人工/定时重新裁决 `recheck`；解冻特批放行 `unfreeze`；配额恢复放行 `quota_release`。

### 7.3 冻结与解冻配额

- **冻结**：门禁规则 2/3 命中时状态 `frozen`，`frozen_at=now()`。冻结中的变更可：
  1. 申请解冻特批：`frozen → pending_approval`，创建 `unfreeze` 审批（`required_permission=change:unfreeze`）；通过 → `approved`（决策类型 `unfreeze`，**单次放行、不占用每日解冻配额**）；拒绝 → `frozen`。
  2. 定期重算：后台任务或人工触发 `recheck`；若冻结条件不再满足（预算恢复 ≥20% 且无 1 小时内故障），进入 `queued`。
- **配额队列**：状态 `queued` 的变更按提交时间 FIFO 排队；每日配额默认 `5` 个（UTC 日期），后台任务 `tasks/change/` 使用行锁/PostgreSQL advisory lock 防止多副本重复放行：
  - 当日已放行数量 = `COUNT(*) FROM quota_usages WHERE quota_key='unfreeze_release' AND usage_date=当日`；
  - 按 `created_at ASC` 依序放行，达上限停止；放行写 `quota_usages`、写 `change_gate_decisions(decision_type=quota_release)` 并转 `approved`；
  - 释放前再次检查预算仍满足条件，否则退回 `frozen`；
  - 高优先级（`high_priority=true`）变更可申请插队：`queued → pending_approval`，创建 `priority_jump` 审批（`required_permission=change:priority_jump`）；通过即放行（写 `quota_usages`、决策类型 `quota_release` + 规则 `priority_jump`），拒绝退回 `queued`。
- 配额放行仅适用于非紧急的 `Standard / Normal` 变更；`Emergency` 不会进入冻结流程。

---

## 8. 审批与权限模型

### 8.1 新增权限码

| 权限码 | 说明 | 默认预置角色（init_data.py） |
|---|---|---|
| `change:list` | 查看变更列表/详情/时间线/审批记录 | admin、operator、viewer、auditor |
| `change:create` | 创建变更、门禁预检 | admin、operator |
| `change:update` | 维护影响对象（确认/拒绝 suggested、手工添加）、申请解冻/插队 | admin、operator |
| `change:cancel` | 取消变更（创建人或管理权限） | admin、operator |
| `change:approve` | 高风险审批（high_risk） | admin、operator |
| `change:unfreeze` | 解冻特批审批（unfreeze） | admin |
| `change:priority_jump` | 高优先级插队审批（priority_jump） | admin、operator |
| `change:retro` | 紧急变更事后补录审批（emergency_retro） | admin、operator |
| `change:operate` | 重新裁决、Phase 2 灰度推进/暂停/手动回滚 | admin、operator |
| `change:manage` | 管理操作（关联工单/执行、强制取消等） | admin |
| `change_slo:list` | 查看 SLO 配置 | 全角色 |
| `change_slo:create/update/delete` | 维护 SLO 配置 | admin、operator |
| `change_freeze:list/create/delete` | 封禁窗口（复用现有权限码，不改名） | 现有配置 |

### 8.2 审批规则

- 单级或签：任意拥有审批任务 `required_permission` 权限的用户可执行同意/拒绝；审批任务列表按权限过滤。
- 禁止自批：审批人不得是该变更创建人（`creator_id`）或解冻/插队申请发起人（`requested_by`），`is_superuser` 除外。
- 审批动作写 `change_approvals`（`decided_by/decided_at/comment`）并同时在 `change_events` 留痕；审批记录不可修改。
- 审批通过与状态迁移在同一事务中完成，并更新 `change_requests`。
- 系统自动审批任务（high_risk）的 `requested_by` 为系统账号或 NULL，避免阻断“创建人之外审批”。

---

## 9. 影响对象解析与 AI 建议层

### 9.1 确定性 `impact_resolver`（权威来源）

输入：

- CI 回调/建单参数：文件清单（路径、类型、增删行）、`repo_url` / `code_ref`、业务应用 ID、资源 ID、部署目标；
- 业务应用选择：`cmdb_business_apps`；
- SQL 数据库变更由独立 `sql_change` 模块承接（`docs/sql-change-design.md`），其目标 DB 资源/表名可作为关联影响输入（一期不建强耦合 FK，按需通过单号引用）。

解析规则（输出写入 `change_impact_targets`，`status=confirmed` 或待确认 `suggested`）：

1. 显式传入的业务应用/资源 → 直接确认（`source=ci/user`）；
2. `repo_url` 按规范化规则匹配 `cmdb_business_apps.repo_url` → 业务应用（`source=rule`，evidence 记录 repo_url）；
3. K8s/部署目标资源（若带 `app` 标签）→ 归属业务应用（`source=rule`）；
4. CMDB 拓扑展开：沿 `belongs_to` / `relates_to` / 应用 `dependencies` 展开上下游与共享资源；当前已实现一跳 `dependencies` 内部应用声明展开（`source=cmdb_topology`、`status=suggested`、`confidence=medium`，evidence 记录 from_app_code/dependency），直接依赖引用的应用不会被递归展开；其余多跳/环境过滤待后续扩展；
5. 未识别的文件路径/说明文本不猜测，交由人工选择或 AI 建议层。

门禁/分级/预算只读取 `confirmed` 目标；若变更涉及的核心链路应用或高风险目标仅存在 `suggested`（特别是 AI 提出），前端标红提示并要求确认；审批人可见全部 suggested 目标与 evidence。

### 9.2 AI Agent（建议层，非权威）

延续 `docs/ai-agent-mcp-design.md` 场景 5“上线变更风险预检”，平台不引入 LLM 依赖：

- **数据读取**：外部 Agent 编排层通过 MCP 工具读取变更详情、变更文件、影响对象、CMDB 应用/拓扑与当前版本；平台已提供只读工具 `get_change_detail`、`list_change_files`、`list_change_impact_targets`、`get_app_current_version`（以及既有 `get_app_overview`、`get_app_topology`）；git diff 正文由外部 Git MCP / Agent 侧仓库访问能力读取。
- **适用场景**：
  - 影响对象候选发现（模糊文件路径、PR 描述、配置 diff 语义），输出候选 `business_app/resource` + 置信度 + 证据；
  - 风险摘要、检查清单、回滚方案检查建议；
  - 事后关联：疑似导致 incident 的变更排序（Phase 3）。
- **回写边界**：Agent 通过机器对机器接口 `POST /api/v1/integrations/agent/changes/{change_id}/analyses` 提交结构化分析结果（`X-Agent-Token` 头，对应新增 `BINGOPS_CHANGE_AGENT_TOKEN`，未配置时拒绝，fail-closed）：
  - 只写入 `change_analyses`，并把候选对象以 `source=ai_agent`、`status=suggested` 写入 `change_impact_targets`（已存在同目标不覆盖；不修改 `confirmed` 行）；
  - 新增依赖建议通过 `new_dependencies: [{from_app, to_app, kind, evidence, confidence}]` 写入 `result.new_dependencies`，只作建议，**不自动写 CMDB**；
  - 同时写一条 `change_events`（`actor_type=system` 或约定 agent 标识，payload 记录 analysis_id）；
  - 不能修改状态、影响对象确认状态、审批、门禁或执行记录。
- **约束与降级**：
  - 结果必须为 JSON Schema 结构化输出，服务端校验 `target_id` 真实存在与类型匹配，拒绝不存在的对象；
  - 调用前脱敏（不得将密钥/凭据/完整连接串送入模型），记录 `model_name/prompt_version` 以供审计；
  - 超时或失败仅记录 failed，不影响主流程；门禁不依赖 AI；
  - Phase 3 后再基于人工采纳/拒绝数据评估命中率与误报率，达标前 AI 建议永远不自动转 `confirmed`。

---

## 10. CI 验证流水线

### 10.1 阶段与必需策略

阶段枚举：`static_analysis`、`unit_test`、`integration_test`、`security_scan`。

默认必需阶段（可在服务层常量/后续配置调整）：

| determined_type | static_analysis | unit_test | integration_test（预发） | security_scan |
|---|---|---|---|---|
| Standard | 必需 | 必需 | 必需 | 必需 |
| Normal | 必需 | 必需 | 必需 | 必需 |
| Emergency | 必需 | 必需 | 跳过（预发），无需回调 | 必需 |

- 建单后不再立即初始化阶段/进入 verifying：状态 `created → collecting → pending_confirmation`；由人工确认（`POST /changes/{id}/confirm`）后重新分级，
  - `BINGOPS_CHANGE_VERIFICATION_ENABLED=true` 时初始化 `verification_stages`（必需阶段 `pending`，无需阶段 `skipped` 且 `required=false`）并进入 `verifying`；
  - 默认 `false`（当前 Jenkins 无法产出四阶段回调）：确认后直接进入 `pending_gate` 并触发门禁裁决。
- 所有必需阶段为 `passed`/`skipped`（skipped 仅限非必需）→ 自动进入 `pending_gate` 并触发门禁评估；
- 任一必需阶段 `failed` → 状态 `verification_failed`（终态），不可再进入门禁。

### 10.2 CI 回调契约

`POST /api/v1/ci/changes/{change_id}/stages/{stage}`

- 鉴权：请求头 `X-CI-Token` 与环境变量 `BINGOPS_CHANGE_CI_CALLBACK_TOKEN` 比对（新增配置，未配置拒绝全部回调；不走用户 JWT）。
- 请求体：

```json
{
  "status": "passed",
  "report_url": "https://ci.example.com/jobs/123",
  "summary": "unit tests passed",
  "started_at": "2026-12-21T08:00:00Z",
  "finished_at": "2026-12-21T08:03:00Z"
}
```

- 允许的阶段状态迁移：`pending → running / passed / failed / skipped`；`running → passed / failed / skipped`；`passed / failed / skipped` 为阶段终态（MVP 不支持原地重试，失败后需重新发起变更，避免审计歧义）。
- 幂等：重复提交相同状态视为 no-op 返回 200；试图改写终态返回 400（ValidationError）。
- 阶段更新与状态推进、`change_events` 写入同事务；回调成功后返回统一响应信封及最新变更状态摘要。

### 10.3 执行回调契约（外部 CI/CD，机器对机器）

- **登记执行**：`POST /api/v1/ci/changes/{change_id}/executions`（`X-CI-Token`，与验证回调共用 Token）

```json
{
  "provider": "jenkins",
  "rollout_mode": "full",
  "external_ref": "prod/app-gateway#128",
  "external_url": "https://jenkins.example.com/job/prod/job/app-gateway/128/",
  "summary": "helm upgrade app-gateway prod",
  "metadata": {"app": "app-gateway", "env": "prod", "namespace": "povison-plus-web", "tag": "v1.2.3"}
}
```

  - 仅允许变更处于 `approved`：校验通过后创建 `change_executions(status=running, rollout_mode=...)`；
  - `rollout_mode` 默认 `full`（全量发布，当前 Jenkins/helm）：变更 `approved → executing`；`gray`（灰度能力保留）：变更 `approved → graying`；
  - 当前 Jenkins 无灰度能力，统一传 `rollout_mode=full`（或省略）；`gray_scale`/`observe_secs` 由门禁返回并落库保留，但不强制流水线消费；
  - **幂等**：同一变更同 `provider + external_ref` 重复登记返回已有记录；同一变更同一时刻仅允许一个活跃执行（running/observing）。
- **阶段/终态上报**：`POST /api/v1/ci/changes/{change_id}/executions/{execution_id}/events`

```json
{
  "status": "succeeded",
  "summary": "helm upgrade + rollout check passed",
  "report_url": "https://jenkins.example.com/job/prod/job/app-gateway/128/console",
  "metadata": {}
}
```

  - 允许状态：`running`、`observing`（仅 `rollout_mode=gray`）、`succeeded`、`failed`、`rolled_back`、`cancelled`；
  - 映射：`full` 模式 `running` → 变更 `executing`；`gray` 模式 `running` → `graying`、`observing` → `observing`；终态直接对应 `succeeded/failed/rolled_back/cancelled`；
  - 每次上报落 `change_execution_events` 并写 `change_events(execution_reported)`；状态迁移按 §5 矩阵强校验；
  - **终态不可改写**：`succeeded/failed/rolled_back/cancelled` 之后重复上报同终态幂等，不同终态 422；
  - BingOps 不代外部执行回滚；应用版本发布回滚由人工选择上一个稳定 TAG、通过同一 CI/CD 流水线重新发布（通常新建一张变更单走同样门禁），当前 Jenkins 无回滚步骤，正常不上报 `rolled_back`；SQL 变更回滚不走该 CI/CD 通道，由 `sql_change` 模块独立处理；配置变更（Nacos/KMS）亦不在本通道。
- **SLO 检查与自动回滚（灰度能力保留）**：若未来部署架构支持灰度，可由执行器按门禁返回的 `gray_scale`/`observe_secs` 执行，并通过 `rollout_mode=gray` + `observing` 上报；SLO 检查回执/基线噪音源判定作为后备扩展，不依赖 runner。

### 10.4 当前 Jenkins 流水线对接（povison prod 标准 pipeline）

参考：`jenkins-library/file/povison/prod/app-gateway/Jenkinsfile`（prod 下 17 个 Jenkinsfile 阶段基本一致：`Git Code → Build → Upload → Deploy → K8s Deployment Rollout Check → Delete Docker Image`，参数 `TAG` 与 `action=all|build|online`，`post always` 发飞书）。

**能力现状（接入前提）**：

| 维度 | 现状 | 对变更模块的影响 |
|---|---|---|
| 发布方式 | `Deploy` 阶段调用 `deploy.JavaNewDeploy/W...` → `helm upgrade --install ... --history-max=5`，**全量滚动更新** | 只能 `rollout_mode=full`；`gray_scale`/`observe_secs` 不消费，灰度功能保留 |
| 健康检查 | `K8s Deployment Rollout Check` 只检查最新 ReplicaSet `readyReplicas >= minReadyReplicas`（默认 1，最长 300s） | 仅能作为成功/失败判据，不是 SLO 观测，不支持分阶段灰度 |
| 回滚 | 流水线**无回滚步骤**；应用版本回滚通过重新发布旧 TAG 实现（TAG 即版本） | 平台不代执行回滚；失败上报 `failed`；人工新建变更单选择旧 TAG 走同一 Jenkins 流水线与门禁，通常不上报 `rolled_back`；SQL 变更回滚不走本 CI/CD（见 `docs/sql-change-design.md`），配置变更回滚由 Nacos/KMS 负责 |
| 验证能力 | `Build` 为 mvn compile/package 且 `-Dmaven.test.skip=true`，无静态分析/单测/集成测试/安全扫描 | 当前 pipeline 无法产出四阶段验证回调（见 §18 待确认项） |
| 触发粒度 | `action=build` 仅构建镜像；`action=online` 仅 helm 更新；`action=all` 构建+部署 | 仅 `action ∈ {all, online}` 需要走变更门禁与执行回调；`build` 不需要 |

**接入点约定（建议在 Jenkinsfile / shared library 中增加）**：

0. **上报文件差异（可选，供确认页展示）**：`Deploy` 前（或建单后）执行 `git diff --name-status --numstat <previous_tag>..<TAG>`，通过 `POST /api/v1/ci/changes/{change_id}/files`（`X-CI-Token`）上报，前端“同步文件变更”按钮可直接取回。
1. **Deploy 前 Gate 校验**（`action ∈ {all, online}`）：取出/传入本次变更单 `CHANGE_ID`（建议作为 Jenkins 参数，由提单人在 BingOps 建单并完成审批；当前阶段禁止在 Jenkins 存用户 JWT，Jenkins 只持 `X-CI-Token` 调用回调/查询）；确认变更已 `approved`（非 `approved` 直接 `error` 中止，不进入 Deploy）。
2. **Deploy 开始登记执行**：`POST /api/v1/ci/changes/{change_id}/executions`，`provider="jenkins"`、`rollout_mode="full"`、`external_ref="${JOB_NAME}#${BUILD_NUMBER}"`（建议带 `app`/`env` 保证唯一）、`external_url="${BUILD_URL}"`、`metadata={app, env, namespace, helm, tag:TAG, action, build_number, operator:BUILD_USER}`；返回 `execution.id`。
3. **成功后上报**：`K8s Deployment Rollout Check` 通过后调用 `POST .../executions/{id}/events` → `{"status":"succeeded", "summary":"rollout check passed", "report_url":"${BUILD_URL}console"}`。
4. **失败上报**：`Deploy` 或 `Rollout Check` 抛异常时（`try/catch` 或 `post { failure { ... } }`，`action ∈ {all, online}`）调用 `POST .../executions/{id}/events` → `{"status":"failed", "summary":"<阶段+错误摘要>", "report_url":"${BUILD_URL}console"}`；需要回滚时人工新建变更单，选择上一个稳定 TAG 再走同一流水线（`action=online` 或 `all`），若未来流水线内加 `helm rollback` 再按 `rolled_back` 上报。
5. **不需要灰度中间态**：`full` 模式不调用 `observing`，也无需中途 `running` 上报（登记时已是 `executing`）。`graying`/`observing` 回调保留给未来灰度能力，当前不会使用。

参考改动形态（伪代码，接入时按 shared library 封装）：

```groovy
stage("Deploy"){
    when { expression { "${params.action}" ==~ /(online|all)/ } }
    steps { script {
        if (!env.CHANGE_ID) { error "部署前必须先在 BingOps 创建并审批变更，传入 CHANGE_ID" }
        // 1) 调用 BingOps 确认变更已 approved（或由 gate 接口返回）
        // 2) 登记 execution，保存 EXEC_ID
        try {
            deploy.JavaNewDeploy("${buildParam.server_name}", "${buildParam.kubeconfig}", "${buildParam.helm}", "${buildParam.namespace}", "${buildParam.file}", "${TAG}", "${buildParam.env}")
        } catch (err) {
            // 上报 failed（execution events）后重新抛错
            throw err
        }
    } }
}
stage("K8s Deployment Rollout Check"){
    when { expression { "${params.action}" ==~ /(online|all)/ } }
    steps { script {
        try {
            function.checkK8sDeploymentRollout("${buildParam.kubeconfig}", "${buildParam.helm}", "${buildParam.namespace}", 1, 300)
            // 上报 succeeded（execution events）
        } catch (err) {
            // 上报 failed（execution events）后重新抛错
            throw err
        }
    } }
}
```

**待补齐/待确认（接入前）**：

- **验证阶段门控**：当前 Jenkins Build 跳过测试且无静态分析/集成/安全扫描，若保留四阶段默认必需策略，建单后无法自动到达 `pending_gate`；需要二选一：① pipeline 后续补齐对应验证阶段并回调 `stages/{stage}`；② 将验证必需阶段改为配置化/本阶段允许上报 `skipped` 带原因（待确认后再改代码）。
- **变更单来源**：`action=online|all` 需事先有可变单 `CHANGE_ID`；若希望 Jenkins 自动建单（用 `TAG`、应用名、操作人 `BUILD_USER`），需为 Jenkins 提供机器建单/gate 接口（当前仅支持带用户权限创建或先人工建单）。

---

## 11. Provider 抽象

位于 `services/change/providers/`，便于 Phase 1 Mock 与 Phase 3 真实集成切换，并支持门禁 fail-open 降级：

| Provider | 职责 | Phase 1 | Phase 3 |
|---|---|---|---|
| `BudgetProvider` | 返回各业务应用已消耗不可用分钟、最近故障时间、连续变更失败次数 | `MockBudgetProvider`（按配置/测试注入） | Prometheus/VM 适配器；连续失败可由变更历史计算 |
| `IncidentProvider` | 查询业务应用是否有活跃 P1+ 告警/事件 | Mock / 读取 alerts 模块事件 | 直连 alerts 事件 + 夜莺 OpenAPI |
| `Notifier` | 变更事件飞书通知 | 复用 `core/feishu_bot.py`（总闸默认关闭） | 同左 |
| `ImpactResolver` | 确定性影响对象解析 + CMDB 图谱 | 规则 + CMDB 查询（repo_url/标签/拓扑） | 同左增强 |
| `DeploymentProvider`（外部执行） | 发布执行由外部 CI/CD 承载：当前 Jenkins 全量 helm 发布（`full`），灰度阶梯/观察时长作为能力保留（`gray`） | 已提供执行登记/终态回调（`change_executions`，`rollout_mode` 默认 `full`） | 灰度执行器/SLO 检查回执与自动回滚判定回调（待部署架构具备灰度能力）；不依赖 runner |

门禁降级策略：

| 故障 | 行为 |
|---|---|
| `BudgetProvider` 不可用/超时 | 记事件 `provider_degraded`，改走人工审批（`pending_approval`，`rules_triggered += provider_degraded`），不阻塞流程 |
| 门禁规则异常/内部错误 | 降级为人工审批并告警，不得静默放行 |
| 外部 CI/CD 长时间无回调/失联 | 保持 `executing/graying/observing` 由人工确认；由流水线超时后回调 `failed/rolled_back`，平台不代执行回滚 |
| 预算数据异常 | 基线对比/异常检测触发告警并人工确认 |

---

## 12. API 设计

前缀 `/api/v1`，成功响应沿用 `success_response / paginated_response` 统一信封，错误沿用 `BingOpsError` 异常体系；变更相关接口新增权限码见 §8。

### 12.1 变更单

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/changes` | `change:create` | 轻量创建变更：输入主应用/旧版本（可空自动读 CMDB 当前版本）/新版本/标题等；自动写影响对象与 CMDB 依赖建议，进入 `pending_confirmation`；返回详情 |
| GET | `/api/v1/changes/app-current-version` | `change:create` | 读取应用当前部署版本（CMDB k8s_workload.fields.images 解析 tag；支持 env 标签过滤） |
| GET | `/api/v1/changes` | `change:list` | 分页列表；过滤 status/determined_type/risk_level/business_app_id/creator_id/时间窗/keyword |
| GET | `/api/v1/changes/{change_id}` | `change:list` | 详情：基础信息、分级快照、影响对象（含 suggested）、文件、验证阶段、最新门禁决策、审批、事件时间线、execution 记录与上报事件、AI 分析 |
| POST | `/api/v1/changes/{change_id}/diff/sync` | `change:update` | 同步文件变更：调用外部 Git Diff 服务拉取文件差异，或返回 CI 已上报结果 |
| POST | `/api/v1/changes/{change_id}/confirm` | `change:update` | 确认影响范围/文件变更：重新自动分级，按配置进入验证或直接门禁裁决 |
| POST | `/api/v1/changes/{change_id}/cancel` | `change:cancel` | 取消（允许状态见 §5） |
| POST | `/api/v1/changes/{change_id}/recheck` | `change:operate` | 重新执行门禁裁决（frozen/pending_gate/queued 场景），写 `recheck` 决策 |
| POST | `/api/v1/changes/gate/preview` | `change:create` | 无状态门禁预检（输入应用/级别/风险/文件摘要，返回决策但不落库），供 CI gate 查询；实现时注意注册在 `/{change_id}` 之前 |

### 12.2 影响对象

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/changes/{change_id}/impact-targets` | `change:update` | 手工添加目标（`status=confirmed`，`source=user`） |
| PATCH | `/api/v1/changes/{change_id}/impact-targets/{target_id}` | `change:update` | 确认/拒绝 suggested（body `{status: confirmed|rejected}`），记录确认人与时间 |
| POST | `/api/v1/changes/{change_id}/impact-resolve` | `change:update` | 重新运行确定性 impact_resolver |

### 12.3 验证与执行回调（机器对机器）

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| POST | `/api/v1/ci/changes/{change_id}/files` | `X-CI-Token` | CI 上报文件差异（`base_ref/head_ref/files[]`），自动覆盖写入 `change_files` |
| POST | `/api/v1/ci/changes/{change_id}/stages/{stage}` | `X-CI-Token` | CI 上报验证阶段结果，见 §10.2 |
| POST | `/api/v1/ci/changes/{change_id}/executions` | `X-CI-Token` | 外部 CI/CD 登记发布执行（`rollout_mode=full`：approved → executing；`gray`：→ graying；幂等） |
| POST | `/api/v1/ci/changes/{change_id}/executions/{execution_id}/events` | `X-CI-Token` | 外部 CI/CD 上报终态/进度（`executing`/`graying`/`observing`/`succeeded`/`failed`/`rolled_back`/`cancelled`；终态不可改写） |

### 12.4 审批

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/v1/change-approvals` | `change:list` | 待审/历史列表（按 `status/approval_type/change_id` 过滤；待审列表按用户权限过滤） |
| POST | `/api/v1/change-approvals/{approval_id}/approve` | 任务 `required_permission` | 同意（body `{comment}`），禁止自批 |
| POST | `/api/v1/change-approvals/{approval_id}/reject` | 任务 `required_permission` | 拒绝（body `{comment}`） |
| POST | `/api/v1/changes/{change_id}/unfreeze-requests` | `change:update` | 冻结变更申请解冻特批（frozen → pending_approval） |
| POST | `/api/v1/changes/{change_id}/priority-jump-requests` | `change:update` | queued 且 high_priority 申请插队（queued → pending_approval） |

### 12.5 SLO / 预算 / 封禁

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/v1/change-slos` | `change_slo:list` | SLO 配置列表（可按 business_app_id 过滤）；仅返回启用中的配置（停用配置不在列表返回，可通过 PUT 重新启用或直接删除） |
| POST | `/api/v1/change-slos` | `change_slo:create` | 新建/启用 SLO 配置（同一应用仅一个 enabled） |
| PUT | `/api/v1/change-slos/{slo_id}` | `change_slo:update` | 修改目标/窗口/查询配置 |
| DELETE | `/api/v1/change-slos/{slo_id}` | `change_slo:delete` | 删除/停用 |
| GET | `/api/v1/changes/budgets` | `change:list` | 按业务应用查询当前错误预算状态（剩余比例、已消耗、最近故障、连续失败） |
| GET/POST/DELETE | `/api/v1/change-freezes` | `change_freeze:*` | 封禁窗口（新 canonical 路径；原 `/api/v1/tickets/freezes` 保留为兼容别名，委托到变更模块 `freeze_service`） |

### 12.6 AI 分析回写（机器对机器）

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| POST | `/api/v1/integrations/agent/changes/{change_id}/analyses` | `X-Agent-Token`（`BINGOPS_CHANGE_AGENT_TOKEN`） | 写入 `change_analyses`、候选影响对象（`source=ai_agent`、`status=suggested`）、变更事件；不改变状态/确认状态 |

### 12.7 工单/执行关联

- 关联查询包含在变更详情中；写入由服务层内部在事件流转时维护（如变更失败关联 incident 工单、外部执行回调写 `change_executions` / `change_execution_events`）。
- 历史 `ticket_type='change'` 单据不做数据迁移；旧工单详情可展示关联的新变更单（如有）。

---

## 13. 与现有模块的集成和迁移

### 13.1 工单（ticket）

- 工单继续负责日常申请、故障上报、告警自动创建的 incident 工单；
- 新变更不再创建 `ticket_type='change'` 工单；旧 change 工单只读保留；
- 关联通过 `change_ticket_links`：`incident`（故障关联）、`ops_request`（需人工操作的配合工单）、`rollback`（回滚工单）、`related`；
- 告警/事件的 P1 判定与紧急变更校验通过 `IncidentProvider` 读取 alerts/工单，不耦合表结构。

### 13.2 封禁窗口（change_freezes）

- 表结构、数据、`job_service` 下发门控逻辑不变；
- 服务归属迁至 `services/change/freeze_service.py`（原 `services/change_freeze_service.py` 保留兼容导出或转发）；
- 新接口 `/api/v1/change-freezes`，旧 `/api/v1/tickets/freezes` 保留兼容；
- 权限码沿用 `change_freeze:list/create/delete`。

### 13.3 SQL 数据库变更（独立模块）

- SQL 数据库变更已拆为独立同级模块 `sql_change`，完整设计见 `docs/sql-change-design.md`；**不并入 change 模块**（否决 `change_kind='database'`：SQL 预检、binlog 反解、在线 DDL 策略、SQL hash 锁定是数据库专属逻辑，塞入通用变更单会导致职责膨胀与双状态机）；
- 边界：change 模块负责通用发布治理（CI 验证/自动分级/错误预算/门禁/外部执行回调），`sql_change` 负责数据库变更专属生命周期（校验/审批/预检/执行/回滚产物）；两者共享封禁窗口、飞书通知、OSS 与 RBAC 内核，执行通道各自独立（SQL 模块按其设计文档走自身执行链路，与 change 模块无关）；
- 协作：一期不建强耦合 FK；如一次发布包含 SQL 变更，可按单号引用（后续按需增加 `change_sql_links` 关联表）；同一变更禁止双审批；
- 旧 ticket 侧 SQL 字段（v39）的迁移、回填与清理方案统一由 `docs/sql-change-design.md §12` 承接（v43 建 SQL 模块表，隔离在本模块之外）。

### 13.4 与 jobs / runner 解耦（外部 CI/CD 执行通道）

- change 模块**不调用 `job_service`、不依赖 `job_executions` / runner**；不新增外键，不要求 runner 支持多步/灰度/回滚；
- 发布执行由外部 CI/CD 流水线承载：流水线在 gate 阶段调变更门禁（或读取已放行结果与 `gray_scale`/`observe_secs`），执行中/终态通过 `POST /api/v1/ci/changes/{id}/executions[/events]` 回调登记；
- `jobs` 任务系统不受影响：仅保留反向的封禁窗口门控（`job_service` 下发任务时读 `change_freezes`），与变更执行无关；
- 未来如需接其他执行器（如 Argo Rollouts/部署平台 API），只需按其形态适配回调/轮询，不改 `change_requests` / 审批 / 门禁模型。

### 13.5 通知（飞书）

- 复用 `core/feishu_bot.py` 私聊卡片，发送采用事务提交后 fire-and-forget，失败仅记日志；
- 通知节点：变更创建/待审批、审批结果、冻结/解冻、配额放行、门禁拒绝、外部执行终态（成功/失败/回滚）；
- 配置：`BINGOPS_CHANGE_NOTIFY_ENABLED`（默认 false，fail-safe）、`BINGOPS_CHANGE_NOTIFY_WEB_BASE_URL`（详情页基址，用于跳转按钮）。

### 13.6 前台入口与旧数据

- 前端导航新增独立「变更管理」菜单（列表、新建、详情时间线、审批中心、SLO/预算配置、封禁日历）；
- 原「工单」中 change 类型保留历史查看与提示“新变更请前往变更管理”；
- 变更详情页展示来源徽标：`系统识别` / `CMDB 拓扑` / `AI 建议（需确认）` / `人工确认`。

---

## 14. 配置项（新增 Settings，前缀 BINGOPS_）

```text
change_ci_callback_token            # CI 回调 Token（空=拒绝回调，fail-closed）
change_agent_token                  # AI 分析回写 Token（空=拒绝回写，fail-closed）
change_verification_enabled         # 确认后是否走 CI 四阶段验证，默认 false（当前 Jenkins 无可四阶段回调）
change_git_diff_service_url         # 外部 Git Diff 服务地址；空=仅用 CI 上报文件差异
change_git_diff_service_token       # 外部 Git Diff 服务 Bearer Token
change_notify_enabled               # 飞书通知总闸，默认 false
change_notify_web_base_url          # 前端变更详情页基址

# 分级/门禁默认参数（与已确认方案一致）
change_freeze_threshold             # 0.20
change_conservative_threshold       # 0.50
change_conservative_start_gray      # 5
change_conservative_observe_multiplier  # 2
change_consecutive_failure_threshold    # 2
change_incident_pause_minutes       # 60
change_daily_unfreeze_quota         # 5
change_line_upgrade_threshold       # 500
change_gray_standard                # 10,30,100
change_gray_normal                  # 5,10,30,100
change_gray_emergency               # 50,100
change_emergency_observe_secs       # 60
change_default_observe_secs         # 300

# Provider（Phase 1 可选）
change_budget_provider              # mock（默认） | prometheus（Phase 3）
change_mock_budget_json             # Mock 预算/故障/连续失败配置（测试/演示用）
```

所有配置需同步写入 `core/config.py` 与 `.env.example`；默认参数校验：`0 < freeze_threshold < conservative_threshold < 1`、灰度阶梯严格递增并以 100 结尾、时长为正、配额非负。

---

## 15. 自监控、可靠性与并发

### 15.1 并发与幂等

- 状态迁移、审批通过/拒绝、配额放行：事务内 `SELECT ... FOR UPDATE` 锁定变更行；
- 审批：部分唯一索引保证同一变更同一类型仅一个 pending；
- 配额：`quota_usages` 唯一约束 + 事务级 advisory lock（按 `quota_key + date`）保证多副本下不超发；
- CI 回调：同阶段终态后拒绝改写，重复相同状态幂等；执行回调同 provider+external_ref 登记幂等、终态不可改写、重复终态幂等；
- 后台任务（配额放行、重算）设计为幂等，任何时刻可重入。

### 15.2 门禁自身监控（Phase 3 接入指标）

| 指标 | 目标 |
|---|---|
| 门禁决策延迟 P99 | < 10 秒 |
| 自动回滚成功率（Phase 2） | > 95% |
| 误回滚率（Phase 2） | < 5% |
| 冻结触发频率 | < 2 次/月 |
| 门禁降级为人工审批次数 | 记录并告警 |

### 15.3 安全与审计

- 所有状态迁移、决策、审批、配额放行、影响对象确认、AI 回写均落 `change_events` 或不可变快照表；
- `change_gate_decisions.budget_snapshot` 保存各应用预算输入，支持复盘回放；
- AI 回写接口与 CI 回调接口均使用独立机器 Token 且 fail-closed；
- 审批禁止自批（superuser 除外）；权限码接入现有 RBAC。

---

## 16. 测试与质量要求

现有 BingOps 缺少自动化测试与 CI，本模块要求补齐（至少覆盖本模块核心逻辑）：

1. **自动分级单测**（pytest 表驱动）：配置-only→Standard、代码→Normal/medium、schema→Normal/high/需审批、核心应用→Normal/high、单文件 500 行边界（500 不升级、501 升级、多小文件合计超阈不升级）、声明 Normal 不降级、缺文件信息保守 Normal、Emergency 需 P1+bugfix 否则降级 Normal、Emergency 跳过阻塞审批。
2. **预算计算单测**：99.9% 30 天=43.2 分钟；消耗 25→剩余 42.1%；消耗超限 clamp 0；rolling_30d/calendar_month 天数差异；无 SLO 配置处理。
3. **门禁决策单测**：Emergency 快灰度 [50,100]/60s；1 小时内故障暂停；剩余 <20% 冻结；20%~50% 保守（5% 起步、观察 ×2、高风险/需审批→审批）；≥50% 标准；连续失败 ≥2 强制降级；多应用取最差；无 SLO 配置规则。
4. **状态机单测**：全部合法/非法迁移、终态判断、取消清理 pending 审批。
5. **审批与权限单测**：或签权限校验、禁止自批、并发审批唯一 pending、拒绝回退（rejected/frozen/queued）。
6. **配额单测**：每日 5 个 FIFO、第 6 个留待次日、高优先级插队需审批、解冻特批不占配额、多副本并发不超发。
7. **影响对象测试**：repo_url→app、显式目标、拓扑展开深度/环境、AI suggested 不进入门禁、确认/拒绝状态机。
8. **CI 回调与执行回调测试**：必需阶段策略（Emergency 跳过 integration_test）、失败终态、幂等、Token fail-closed；外部执行登记幂等/同变更单活跃执行冲突、灰度与观察状态推进、终态不可改写、外部执行记录不依赖 job_executions。
9. **API/集成测试**：PostgreSQL 事务回滚测试（对齐平台模型与迁移）、统一响应信封、权限拒绝、门禁降级 fail-open。
10. **迁移**：`v41_change_module.sql` / `v42_change_intake.sql` 幂等、单事务；更新 `sql/schema.sql` 与 `scripts/init_data.py` 权限种子；CI 执行 `pytest`、`ruff`、`mypy`。

---

## 17. 实施分期

| 阶段 | 交付内容 | 说明 |
|---|---|---|
| Phase 1a | 迁移 v41 + models/schemas/repos + 纯逻辑（grading/budget/gate/state machine）+ 单测 | 先规则与测试，不依赖前端 |
| Phase 1b | 变更单创建/查询/取消 API、CI 回调、验证阶段、`impact_resolver` 基础（显式目标 + repo_url 映射）、事件时间线、权限种子 | 门禁 MVP 入口打通 |
| Phase 1c | 审批服务、门禁重算、冻结/解冻特批、配额队列任务、SLO/预算接口、Mock Provider、飞书通知、外部 CI/CD 执行回调（全量登记/终态；灰度模式保留）、freeze 服务归属迁移、兼容旧 freeze 路由 | 门禁与外部 CI/CD 执行回调闭环，不依赖 runner |
| Phase 1e（已实现） | 轻量提交（主应用/新旧版本）+ `collecting → pending_confirmation → confirm` 中间态；CMDB 当前版本查询；diff/sync + CI files 上报；CMDB 依赖建议；Agent 读 MCP 工具与新增依赖建议回写；迁移 v42 | 开发友好接单与变更分析 Agent 数据底座 |
| Phase 1d | 前端变更管理页面（列表/新建/详情/审批/SLO/封禁日历）、OpenAPI 文档、旧 change 工单兼容展示 | 可日常使用 |
| Phase 2 | 外部 CI/CD 深化：（若部署架构后续支持灰度）启用 `rollout_mode=gray` 与 `observing`、SLO 检查回执/基线噪音源；流水线超时兜底对账；当前 Jenkins 保持 `full` 模式 | 依赖部署架构支持灰度，功能已保留 |
| Phase 3 | 真实 `BudgetProvider`（Prometheus/VM）、`IncidentProvider`（alerts/夜莺）接入、AI 场景 5（风险预检 + 影响对象建议 + 回写接口 + 评测）、SQL 变更模块协同（独立模块见 `docs/sql-change-design.md`，本模块按需关联单号，不承载 SQL 单）、自监控指标 | AI 与真实源接入 |

---

## 18. 风险与待确认项

| 风险/待确认 | 应对 |
|---|---|
| 旧 SQL 变更工单双轨期 | 由 SQL 变更模块独立承接迁移（`docs/sql-change-design.md §12`）：S1 起停新单、活跃旧单窗口内走完、终态单脚本回填；本模块不承载 SQL 单，不存在与 change 的双审批；`change_context` 兼容窗口内按需聚合新旧数据 |
| 指标时序数据源缺失（见 `docs/monitoring-design.md`） | Phase 1 用 Mock Provider 与人工审批降级，不阻塞门禁上线 |
| 外部 CI/CD 未接回调导致变更长时间停在 executing/graying/observing | 约定回调契约与超时补偿：流水线超时后上报 failed/rolled_back；后台对账/人工可识别长时间无进展的 execution；平台不代执行回滚 |
| 当前 Jenkins/helm 只能全量发布，无灰度、无自动回滚；Build 跳过测试且无静态/安全扫描 | 执行按 `rollout_mode=full`，`gray_scale`/`observe_secs` 保留不强制消费；应用版本回滚=新建变更单重发旧 TAG 走同一 Jenkins 流水线；SQL 回滚不走 CI/CD（`sql_change` 独立模块），配置变更回滚由 Nacos/KMS 负责；验证门控默认关闭（`BINGOPS_CHANGE_VERIFICATION_ENABLED=false`，确认后直接门禁），待 pipeline 补齐验证回调后开启；灰度能力待部署架构补齐后启用（§10.4） |
| AI 建议误报/漏报、代码泄露 | 只作 suggested 需人工确认；脱敏、结构化校验、模型/prompt 版本审计、评估指标达标后再考虑自动确认高置信建议 |
| 多副本后台任务重复执行 | 行锁 + advisory lock + 唯一约束；任务幂等 |
| `change_freezes` 服务迁移影响现有工单/job 门控 | 保留表与旧路由/权限，先包装委托再切换内部引用，补回归测试 |
| 与现有无测试/手写迁移体系的摩擦 | 本模块强制补单测/集成测试；迁移脚本幂等单事务，后续推动 Alembic baseline（独立治理项） |
