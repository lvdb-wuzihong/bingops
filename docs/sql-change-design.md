# SQL 变更模块（SQL Change）设计文档

> 状态：设计稿（待评审；旧工单插件形态 P1-a/P1-b 已落地，模块化拆分 S1 起待实施） | 日期：2026-12-21 | 维护者：BingOps
>
> 关联文档：`docs/change-management-design.md`（变更管理）、`docs/ticket-system.md`（工单系统）、`docs/task-system-design.md`（任务执行）、`docs/cmdb-design.md`、`docs/ai-agent-mcp-design.md`
>
> 前身：`docs/ticket-system.md` 旧 §18「SQL 变更工单」（v39 工单类型插件）。本文是 SQL 变更作为**独立领域模块**的完整设计；旧路径迁移方案见 §12。

---

## 1. 背景与定位

### 1.1 背景：为什么从“工单类型插件”拆为独立模块

v39 已按“工单类型插件”形态落地 SQL 变更 P1-a / P1-b：

- `tickets` 表新增 `change_sql` / `sql_hash` / `rollback_sql` / `rollback_kind` / `ddl_strategy` / `snapshot_ref` 6 列；
- `ticket_catalog` 新增 `requires_sql` / `sql_scope`，给「数据库DDL/DML变更」「数据订正」两个事项打标记；
- `services/sql_change_service.py` 用 sqlglot 做静态校验（高危语法拦截、语句类型/表名提取、可逆性判定、规范化 hash）；
- `dispatch_ticket_job` 做了下发时重贴 SQL 的 hash 比对与 `ddl_strategy` 枚举/PolarDB 引擎适配校验。

继续把 SQL 变更留在工单体系内，已出现明显边界问题：

- **状态语义不匹配**：工单状态机（`open → in_progress → resolved → closed`）表达“人的处理进度”，无法表达 SQL 变更专属的“提交 → 审批 → 预检 → 下发 → 执行 → 结果/回滚产物回写 → 归档 / 回滚”生命周期；
- **表字段持续叠加**：`tickets` 同时承载通用申请、故障、执行参数、目标资源与 SQL 字段；`ticket_catalog` 被当作 SQL 能力开关使用，SQL 单的列表/筛选/统计被迫寄生在工单视角；
- **权限粒度不足**：只有 `ticket:*`，无法把“审批 SQL”“下发 SQL 执行”“发起回滚”等数据库高危动作单独授权与审计；
- **执行配置错位**：SQL 变更的执行要素（目标 DB、库名、db_user、DB 凭据条目、策略、预检结果）散落在 `job_params` / 工单字段中，缺少目标级建模与前置预检记录；
- **产物归属错位**：回滚 SQL、执行前快照等产物应归属 SQL 变更单，而非工单附件；
- **与变更管理模块的边界**：`change-management-design.md` 曾计划 Phase 3 以 `change_kind='database'` 把 SQL 并入 change 模块，但数据库变更的预检、binlog 反解、在线 DDL 策略、SQL hash 锁定高度专用，塞进通用变更单会让 change 模块膨胀为“第二套 SQL 系统”。

**决策**：SQL 变更拆出为独立的 `sql_change` 领域模块（同一仓库、同一 FastAPI 进程、同一 PostgreSQL，不做微服务/独立仓库），拥有自己的数据模型、状态机、审批、权限与 API；执行仍统一经 `job_service` → Kafka → runner，不重造执行器；与工单、变更管理成为**同级领域模块**。

### 1.2 定位

- **数据库变更治理与执行控制面**：覆盖 SQL 变更从提交、审批、预检、执行配置、下发执行、结果回写到回滚发起/归档的全生命周期。
- **单一状态源**：SQL 变更全生命周期归 `sql_change_requests`；旧 `ticket_type` 侧 SQL 字段进入兼容/迁移窗口后退出。
- **不引入外部 DBA 平台作为第二状态源**（保留“接入而非跳转”原则）：

| 关系 | 结论 |
|---|---|
| ❌ 不做“跳转” | 工单/平台里点一下跳到 Archery/DMS 发起变更，会导致双状态机、双审批、审计断链（`sql_hash`/封禁拦截/回滚产物全部失效） |
| ✅ 做“接入” | 若未来确需专业能力（审核规则库、执行计划分析、多级会签），把 DBA 平台定位为**执行器**（同 runner）：dispatch 时调其 API 创建任务、状态回写本模块；用户始终只在 BingOps 操作 |
| 触发条件（满足任一才评估） | 需多级审批矩阵（DBA + 应用负责人会签）/ 需独立执行通道（不走 `job_gateways`）/ 需对外提供多租户 SQL 服务 / 团队已在用 Archery 等且依赖其规则 |
| 当前判断 | 四条均不成立；自建方案（校验 + hash 锁定 + 预检 + 策略适配 + 审计）审计链完整 |

- **执行器可替换（执行逻辑与流程解耦）**：

  - 本模块的字段（`sql_text` / `sql_hash` / `rollback_sql` / `rollback_kind` / `ddl_strategy` / `snapshot_ref`）、校验（sqlglot）、审批、预检结果、hash 锁定**均不绑定具体执行器**；
  - `snapshot_ref` 保持通用语义（OSS key / execution 引用，将来可存外部平台任务 ID）；`rollback_sql` 与执行者无关；
  - 将来切换执行器只需两处：① dispatch 增加执行器分流（runner / 外部平台）；② 外部平台状态回调回写本模块。数据模型、校验器、审批流、hash 锁定不改；
  - 因此现在不预埋执行器抽象——等真实外部执行器出现，再按其接口形态抽取，避免纸上抽象抽错。

### 1.3 职责边界

| 能力 | 归属 | 说明 |
|---|---|---|
| SQL 变更单、状态机、时间线 | sql_change 模块 | 本模块核心 |
| SQL 静态校验、规范化 hash、风险分级 | sql_change 模块 | 纯逻辑模块，可单测 |
| SQL 审批（风险审批，单级或签） | sql_change 模块 | 权限码 `sql_change:approve`，禁止自批 |
| 执行目标（DB 资源/库名/账号/凭据引用）与策略 | sql_change 模块 | 凭据只存 `credentials.name` 引用，明文禁入 |
| 前置预检记录与结果解析 | sql_change 模块 | 独立只读 job execution；结果 JSON 留痕 |
| 执行前/后 SQL 哈希锚定、执行关联 | sql_change 模块 + jobs | 通过关联表挂接 `job_executions` |
| 回滚方案/回滚产物（OSS Artifact） | sql_change 模块 | 桶复用 OSS 附件桶 + `sql-change/` 前缀 |
| SQL 回滚执行通道 | sql_change 模块（独立于 CI/CD） | SQL 回滚不走应用版本发布的 CI/CD 流水线（Jenkins/helm/TAG），按本模块“新建回滚单 + 审批 + 下发/人工执行”处理，与 change 模块的 TAG 回滚互不耦合 |
| SQL 执行（runner 入口脚本、binlog 反解） | jobs / runner | 本模块编排调用，不重造执行器 |
| 封禁窗口门控 | 变更管理模块（`change_freezes`） | `job_service.create_execution` 统一校验，本模块无需重复实现 |
| 目标并发锁、参数/密钥校验、Kafka 下发 | jobs 子系统 | 复用 `job_service` |
| DB 资源、引擎/型号、业务应用上下文 | CMDB | 复用；不新建服务目录映射 |
| 审计时间线、RBAC、飞书通知、OSS、统一响应/异常/日志 | 平台内核 | 复用 |
| 通用发布治理（CI 验证/自动分级/错误预算/门禁/灰度） | change 模块（同级） | 见 `docs/change-management-design.md`；SQL 单不并入 `change_requests` |
| 日常申请、故障上报、告警自动工单 | ticket 模块（同级） | 历史含 SQL 字段的工单只读保留，见 §12 |

---

## 2. 设计原则与关键决策

| # | 决策 | 被否决方案与原因 |
|---|---|---|
| 1 | SQL 变更拆为独立 `sql_change` 领域模块，保持模块化单体 | 否决“继续寄生 tickets”（字段/状态机/权限/视角全面错位）；否决“并入 change 模块的 database 子类型”（数据库变更的预检/反解/在线 DDL 逻辑专用，会撑爆通用变更单）；否决“独立微服务/独立仓库”（单人维护成本高、重复 auth/CMDB/告警同步） |
| 2 | SQL 模块单一状态源，不双审批 | 否决“SQL 变更仍需再建工单走工单审批”：审批两遍、状态不一致、审计断链；旧工单 SQL 路径停止新单，迁移窗口双读单写 |
| 3 | 审批所见即所执行（`sql_hash` 锁定） | 否决“靠人工核对 SQL 文本”：审批对象与执行 SQL 必须经规范化 hash 严格锚定，不一致直接 422，需重新提交 |
| 4 | 静态校验只做预审拦截，不生成 DML 回滚 | 否决 goInception（MySQL-only 常驻服务，回滚依赖自身执行通道，接入即外包 SQL 执行权）；否决“静态解析推断 DML 旧值”（UPDATE/DELETE 的回滚值取决于运行时命中的行，必然出错）；引入 sqlglot 仅做解析与可逆性判定 |
| 5 | 回滚分层：DML 走 binlog before image 反解；DDL 按可逆性分档；执行前快照兜底 | 否决“全自动回滚”：runner v37 已整体下线回滚能力（从未实现 undo，内联 shell 重跑会产生“假成功回滚”）；回滚是独立高危操作，必须人工二次确认并经审批 |
| 6 | 执行方式可声明（`ddl_strategy`）+ 引擎适配 | 否决“一种策略打天下”：大表 DDL 需 pt-osc/gh-ost、PolarDB 需内核 DDL、离线/人工需 manual；不同策略对应不同回滚路径 |
| 7 | 执行统一经 `job_service`，runner 不做 SQL 业务校验 | 延续任务系统纪律：runner 是通用执行面，不承载审批/RBAC/封禁/白名单/SQL 业务逻辑；安全前提是 Kafka 内网 + 控制面唯一生产者 |
| 8 | 平台不引入 LLM 依赖 | 延续 `docs/ai-agent-mcp-design.md`：AI 仅作为外部 Agent 经 MCP 只读查询 SQL 变更上下文，不参与审批/放行决策 |
| 9 | 旧 v39 工单侧资产渐进迁移，不双轨审批 | 旧 SQL 工单与字段保留只读/兼容窗口，新单停止从工单路径创建；活跃旧单允许在窗口内按旧路径流转至终态；窗口结束后清理旧入口与列（见 §12） |
| 10 | 模块内权限码独立 `sql_change:*` | 不复用 `ticket:*`：SQL 审批、下发、回滚是数据库高危动作，必须可单独授权、单独审计；不硬编码新全局角色名，任意拥有权限码的用户可审（禁止自批，超管除外） |

三原则（继承自原 SQL 变更设计，语义不变）：

| 原则 | 含义 |
|---|---|
| **审批所见即所执行** | `sql_hash` 锁定：审批的 SQL 与执行的 SQL 字符串不一致 → 422，必须重新提交审批 |
| **回滚分层** | 可逆语句自动生成（auto）/ 不可逆强制人工方案（manual）/ 执行前快照兜底（snapshot） |
| **执行方式可声明** | `ddl_strategy` 区分直执行 / pt-osc / gh-ost / 人工，不同策略对应不同回滚路径 |

---

## 3. 模块结构与目录规划

沿用 BingOps 的 API → Service → Repository → Model 分层与 `BaseMixin` 约定（标准业务表含 `id/created_at/updated_at`，不可变表仅 `created_at`，关联表使用联合/独立主键）。

```text
bingops/
├── models/sql_change/
│   ├── __init__.py
│   ├── request.py      # SqlChangeRequest, SqlChangeTarget
│   ├── approval.py     # SqlChangeApproval
│   ├── execution.py    # SqlChangePrecheck, SqlChangeExecutionLink, SqlChangeArtifact
│   └── event.py        # SqlChangeEvent
├── schemas/sql_change/
├── repositories/sql_change/
├── services/sql_change/
│   ├── validation.py   # sqlglot 校验/规范化/hash（自 services/sql_change_service.py 迁入）
│   ├── grading.py      # 风险分级/审批判定（纯函数，可单测）
│   ├── state.py        # 状态机迁移矩阵（纯函数，可单测）
│   ├── request_service.py
│   ├── approval_service.py
│   ├── target_service.py    # 目标 DB/凭据引用/策略校验
│   ├── precheck_service.py  # 独立只读预检 job + 结果回写
│   ├── dispatch_service.py  # hash 复核 + job_service 下发 + secrets 展开
│   ├── result_parser.py     # ::bingops-result:: 行解析、分段拼接、回写
│   ├── artifact_service.py  # OSS 产物归档/下载代理
│   ├── rollback_service.py  # 回滚单创建、原单 rolled_back 联动
│   └── notify.py            # 飞书私聊通知
├── api/v1/sql_change/
│   ├── sql_changes.py
│   ├── sql_change_approvals.py
│   └── sql_change_artifacts.py
└── tasks/sql_change/
    └── reconciler.py   # 执行终态对账（漏事件兜底）、日志保留清理衔接
```

- 新配置统一加在 `core/config.py` 的 `Settings`（前缀 `BINGOPS_`），环境变量同步补充到 `.env.example`；
- 迁移文件：`sql/migrations/v43_sql_change_module.sql`（v41 为变更管理模块、v42 为变更接单增强，见 `docs/change-management-design.md`），并同步 `sql/schema.sql` 与 `scripts/init_data.py` 权限种子；
- `services/sql_change_service.py` 在迁移窗口内保留为兼容薄封装（旧工单路径仍 import），S1 起新代码只依赖 `services/sql_change/`；旧路径停用后删除兼容文件。

---

## 4. 数据模型

主键统一沿用平台 `BIGSERIAL` 风格（不使用 UUID）。SQL 变更单号格式 `SQL-{id:08d}`，沿用 `TK-{id:08d}` / `CHG-{id:08d}` 的“flush 取主键后回填”做法。

### 4.1 sql_change_requests（SQL 变更单主表，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_no | VARCHAR(32) UNIQUE | 单号 `SQL-{id:08d}` |
| change_kind | VARCHAR(16) NOT NULL DEFAULT 'change' | `change`（正常变更）\| `rollback`（回滚单） |
| rollback_of_id | BIGINT → sql_change_requests(id) ON DELETE SET NULL | 仅回滚单非空，指向被回滚的原变更单 |
| title | VARCHAR(256) NOT NULL | 标题，必填 |
| description | TEXT | 描述 |
| sql_scope | VARCHAR(8) NOT NULL DEFAULT 'both' | 允许的语句范围 `dml` \| `ddl` \| `both`（校验器强制） |
| sql_text | TEXT NOT NULL | 变更 SQL（审批对象；**创建后不可修改**） |
| sql_hash | VARCHAR(64) NOT NULL | sha256(规范化 SQL)，审批↔执行一致性锚点 |
| statement_type | VARCHAR(16) NOT NULL | `insert` \| `update` \| `delete` \| `create` \| `alter` \| `drop` \| `command` |
| tables | JSONB NOT NULL DEFAULT '[]' | 解析出的表名列表（去重排序） |
| rollback_sql | TEXT | 回滚 SQL 文本（≤64KB 直接落字段；大 SQL 仅存 artifact） |
| rollback_kind | VARCHAR(16) NOT NULL | `auto` \| `manual` \| `none` |
| rollback_source | VARCHAR(16) | 回滚来源：`manual` \| `ast` \| `binlog` \| `online_ddl`（可空，执行后回写） |
| ddl_strategy | VARCHAR(16) NOT NULL DEFAULT 'direct' | `direct` \| `ptosc` \| `ghost` \| `manual` |
| snapshot_ref | VARCHAR(512) | 执行前快照引用（OSS artifact key / execution 标识） |
| risk_level | VARCHAR(16) NOT NULL DEFAULT 'medium' | `medium` \| `high`（分级规则见 §6.2） |
| business_app_id | BIGINT → cmdb_business_apps(id) ON DELETE SET NULL | 归属业务应用上下文（可选，统计/关联用） |
| creator_id | BIGINT → users(id) NOT NULL | 提交人 |
| status | VARCHAR(32) NOT NULL DEFAULT 'pending_approval' | 主状态，见 §5 |
| status_reason | TEXT | 最近一次状态原因 |
| precheck_status | VARCHAR(16) NOT NULL DEFAULT 'not_run' | `not_run` \| `running` \| `passed` \| `blocked`（最新一次前置预检摘要） |
| precheck_result | JSONB NOT NULL DEFAULT '{}' | 最新一次前置预检结果摘要（完整历史在 `sql_change_prechecks`） |
| approved_at | TIMESTAMPTZ | 审批通过时间 |
| dispatched_at | TIMESTAMPTZ | 最近一次下发时间 |
| finished_at | TIMESTAMPTZ | 执行终态时间（completed / failed） |
| cancelled_at | TIMESTAMPTZ | 取消时间 |
| legacy_ticket_id | BIGINT → tickets(id) ON DELETE SET NULL | v39 工单侧 SQL 单迁移溯源 |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

索引：`(status)`、`(creator_id)`、`(created_at DESC)`、`(risk_level)`、`(business_app_id)`、`(rollback_of_id)`；部分唯一索引 `UNIQUE(legacy_ticket_id) WHERE legacy_ticket_id IS NOT NULL`。

### 4.2 sql_change_targets（执行目标配置，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → sql_change_requests CASCADE | 所属变更 |
| resource_id | BIGINT → cmdb_resources(id) ON DELETE RESTRICT | 目标 DB 实例资源（CMDB） |
| db_name | VARCHAR(128) NOT NULL | 目标库名 |
| db_user | VARCHAR(64) NOT NULL | 数据库登录用户 |
| credential_name | VARCHAR(128) NOT NULL | 凭据目录条目名（`credentials.name`，服务层强校验存在、`is_active` 且 `kind='db_password'`；不存明文） |
| gateway_name | VARCHAR(128) | 显式指定中转网关名（可空 = 按目标 VPC 自动选路） |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

约束：`UNIQUE(change_id, resource_id, db_name)`；索引 `(change_id)`。目标配置仅允许在 `approved` 状态维护；进入执行后冻结。

### 4.3 sql_change_approvals（审批任务，BaseMixin）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → sql_change_requests CASCADE | 所属变更 |
| approval_type | VARCHAR(32) NOT NULL DEFAULT 'risk' | 预留扩展；一期固定 `risk`（风险审批） |
| required_permission | VARCHAR(64) NOT NULL DEFAULT 'sql_change:approve' | 所需权限码 |
| status | VARCHAR(16) NOT NULL DEFAULT 'pending' | `pending` \| `approved` \| `rejected` \| `cancelled` |
| requested_by | BIGINT → users SET NULL | 发起人（系统自动创建时为空） |
| decided_by | BIGINT → users SET NULL | 审批人 |
| comment | TEXT | 审批意见 |
| decided_at | TIMESTAMPTZ | 决策时间 |
| created_at / updated_at | TIMESTAMPTZ | BaseMixin |

约束：部分唯一索引 `UNIQUE(change_id, approval_type) WHERE status='pending'`（防重复挂起审批）；索引 `(status, approval_type)`、`(change_id)`。

### 4.4 sql_change_prechecks（前置预检记录，不可变，仅 created_at）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → sql_change_requests CASCADE | 所属变更 |
| execution_id | BIGINT → job_executions(id) ON DELETE SET NULL | 发起预检的独立只读 job execution |
| ok | BOOLEAN NOT NULL | 是否无硬失败（`false` 表示存在硬失败项） |
| result | JSONB NOT NULL DEFAULT '{}' | 预检结果：版本/各项 binlog 配置/大表判定/是否可自动回滚/警告列表 |
| created_by | BIGINT → users SET NULL | 发起预检的用户 |
| created_at | TIMESTAMPTZ | 创建时间 |

索引：`(change_id, created_at DESC)`。

### 4.5 sql_change_executions（执行关联，不可变 + 解析标记）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → sql_change_requests CASCADE | 所属变更 |
| execution_id | BIGINT → job_executions(id) ON DELETE CASCADE | 关联执行（预检或主执行） |
| purpose | VARCHAR(16) NOT NULL | `precheck` \| `execute` |
| result_parsed_at | TIMESTAMPTZ | 控制面解析结果行并完成回写的时间（幂等防重） |
| created_at | TIMESTAMPTZ | 创建时间 |

约束：`UNIQUE(change_id, execution_id)`；索引 `(execution_id)`（事件回调按 execution 反查）、`(change_id, purpose)`。

### 4.6 sql_change_artifacts（SQL 变更产物，不可变，仅 created_at）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → sql_change_requests CASCADE | 所属变更 |
| kind | VARCHAR(16) NOT NULL | `rollback_sql` \| `snapshot` \| `source_sql` \| `precheck_report` |
| filename | VARCHAR(256) NOT NULL | 文件名 |
| size | BIGINT NOT NULL | 字节数 |
| content_type | VARCHAR(128) | MIME 类型 |
| oss_key | VARCHAR(512) NOT NULL | OSS 对象键；不存签名 URL |
| sha256 | VARCHAR(64) | 文件/内容摘要（大回滚 SQL 分段拼接校验对齐） |
| created_by | BIGINT → users SET NULL | 上传人（系统生成时为空） |
| created_at | TIMESTAMPTZ | 创建时间 |

索引：`(change_id, kind)`。对象键布局：`{BINGOPS_OSS_ATTACHMENT_PREFIX}/sql-change/{change_id}/{uuid}/{filename}`（复用附件桶，按 `sql-change/` 类别命名空间授权）。

### 4.7 sql_change_events（时间线，不可变，仅 created_at）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | BIGSERIAL | 主键 |
| change_id | BIGINT → sql_change_requests CASCADE | 所属变更 |
| actor_type | VARCHAR(16) NOT NULL | `user` \| `system` \| `runner` |
| actor_id | BIGINT → users SET NULL | 操作者 ID（system/runner 可空） |
| action | VARCHAR(64) NOT NULL | 事件动作，如 `created`、`status_changed`、`approved`、`targets_updated`、`precheck_started`、`precheck_finished`、`dispatched`、`execution_finished`、`rollback_generated`、`artifact_written`、`rollback_requested`、`rolled_back`、`cancelled` |
| from_status / to_status | VARCHAR(32) | 状态变更前后值 |
| payload | JSONB NOT NULL DEFAULT '{}' | 事件附加数据（如 execution_id / precheck_id / artifact_id / hash） |
| created_at | TIMESTAMPTZ | 创建时间 |

索引：`(change_id, created_at)`。

### 4.8 复用现有表与 v39 遗留字段处置

- `job_executions`：**不新增列**；通过 `sql_change_executions` 关联；execution 创建仍走 `job_service`（并发目标锁、封禁窗口、参数/密钥校验、Kafka 下发全部沿用）。
- `job_step_logs`：复用其日志通道承载 `::bingops-result::{json}` 机器可读结果行（见 §7.5）。
- `credentials`：复用 `kind='db_password'` 条目；SQL 单只存 `credentials.name`，后端在下发时展开为 Vault 引用写入 `secrets`。
- `change_freezes`：表与门控逻辑不变（归属变更管理模块）；本模块 dispatch 经 `job_service` 自动继承封禁校验。
- `cmdb_resources` / `cmdb_business_apps` / `cmdb_resource_tags`：目标 DB 资源、引擎/型号识别、环境与业务应用上下文。
- `job_gateways`：VPC 自动选路不变；跨 VPC DB:3306 隧道属 runner 能力（见 §9）。
- `tickets` 的 v39 六列（`change_sql` / `sql_hash` / `rollback_sql` / `rollback_kind` / `ddl_strategy` / `snapshot_ref`）与 `ticket_catalog.requires_sql` / `sql_scope`：标记为**废弃遗留列**，迁移窗口内保留兼容，不再写入新数据；清理迁移放 S4（见 §12）。旧 `ticket_approvals` 不迁移为 `sql_change_approvals` 之外的双写，历史审批作为事件/说明归档进 SQL 单。

---

## 5. 状态机

### 5.1 主状态清单

| 状态 | 说明 | 终态 |
|---|---|---|
| `pending_approval` | 已提交，待审批（默认必经；配置允许自动放行时跳过） | 否 |
| `approved` | 审批通过，待配置目标 / 预检 / 下发（或 manual 策略待线下执行登记） | 否 |
| `executing` | 主执行（`purpose=execute`）运行中 | 否 |
| `completed` | 执行成功，回滚材料就绪（可发起回滚单；等待人工归档或以 `rolled_back` 收尾） | 否（可转 `rolled_back`） |
| `failed` | 执行失败（终态，不原地重试） | 是 |
| `rolled_back` | 已通过关联回滚单完成回滚（终态） | 是 |
| `rejected` | 审批被拒绝（终态） | 是 |
| `cancelled` | 已取消（终态） | 是 |

### 5.2 预检子状态（`precheck_status`，不占用主状态）

| 值 | 说明 |
|---|---|
| `not_run` | 未发起过前置预检 |
| `running` | 存在运行中的只读预检 execution（同时刻仅允许一个） |
| `passed` | 最新预检无硬失败（可含警告/降级建议） |
| `blocked` | 最新预检存在硬失败项（见 §7.3；阻断自动执行策略下发） |

### 5.3 迁移矩阵（服务层强校验，非法迁移返回 ValidationError）

| 当前状态 | 允许迁移到 | 触发 |
|---|---|---|
| （创建） | `pending_approval`、`approved` | 建单；默认进入 `pending_approval`；仅当配置 `sql_change_auto_approve_risk_levels` 命中 `risk_level` 时系统自动放行进入 `approved`（写事件，不建审批记录） |
| `pending_approval` | `approved`、`rejected`、`cancelled` | 审批通过 / 审批拒绝 / 提交人或管理取消 |
| `approved` | `executing`、`completed`、`failed`、`cancelled` | `executing`：`direct/ptosc/ghost` 下发成功创建主 execution；`completed`/`failed`：仅 `ddl_strategy=manual` 时人工登记线下执行结果；`cancelled`：尚未开始任何主执行前取消 |
| `executing` | `completed`、`failed` | 主 execution 终态 + 结果行解析回写完成（成功 → `completed`；失败/取消/超时 → `failed`） |
| `completed` | `rolled_back` | 关联回滚单（`change_kind='rollback'`）执行完成；仅 `change_kind='change'` 的原单可迁移 |
| `failed` / `rolled_back` / `rejected` / `cancelled` | （终态） | — |

约定：

- 每次状态迁移在同一事务内写入 `sql_change_events`；受并发竞争的状态（审批、下发、人工登记、执行回写、取消、发起回滚）统一 `SELECT ... FOR UPDATE` 锁定 `sql_change_requests` 行；
- 取消或拒绝时，把该变更所有 `pending` 的 `sql_change_approvals` 置为 `cancelled`；
- **失败终态不可原地重试**：部分 DDL/DML 可能已生效，原地重跑会破坏审计与幂等；需要再次执行时新建 SQL 变更单（可在描述中关联原单号）；
- 回滚单本身执行成功只落 `completed`，不再反向生成“回滚的回滚”；原单与回滚单通过 `rollback_of_id` 双向可查；
- 发起回滚单的前置条件：原单 `change_kind='change'` 且 `status='completed'`，且回滚材料可用（`rollback_sql` 非空，或存在 `kind='rollback_sql'` 的 artifact 可读取全文）；回滚单的 `sql_text` 默认取原单回滚 SQL 全文并重新计算 `sql_hash`，仍需走完整审批与下发流程（人工二次确认，不自动执行）；
- `completed` 后仍允许发起回滚单，不提供自动关闭；列表默认按时间倒序展示。

---

## 6. 静态校验、风险分级与审批

### 6.1 静态校验器（`services/sql_change/validation.py`）

- 依赖：**sqlglot**（纯 Python 解析库，MySQL 方言；支持 PG 方言留 P2）；**不引入 goInception**（理由见 §2 #4）。
- 复用现有 `services/sql_change_service.py` 已实现细节（S1 迁入并保持行为不变）：

| 规则 | 动作 |
|---|---|
| 解析失败 / 空 SQL | 拒绝（422） |
| 语句数 > 1（一次变更只允许 1 条语句） | 拒绝（422），提示拆分提单 |
| `DROP DATABASE` / `DROP SCHEMA` | 拒绝（422） |
| `TRUNCATE` | 拒绝（422，数据不可回滚，引导改用带 WHERE 的 DELETE） |
| 非 DML/DDL 语句（SELECT / GRANT / REVOKE / SET 等） | 拒绝（422） |
| `sql_scope` 不匹配（`dml` 只允许 INSERT/UPDATE/DELETE；`ddl` 只允许 DDL） | 拒绝（422） |
| `UPDATE`/`DELETE` 无有效 `WHERE`（含 `1=1` / `true` 等恒真变体） | 拒绝（422） |
| `DROP COLUMN` / 改类型 / `DROP TABLE` / `RENAME TABLE`（sqlglot 解析为 `exp.Command`） | 放行但 `rollback_kind=manual`，强制人工回滚方案 + 执行前快照 |
| `CREATE TABLE` / `CREATE INDEX` / `ADD COLUMN` / `ADD INDEX` / `RENAME COLUMN` | `rollback_kind=auto`（AST 逆向） |
| `INSERT` / 带有效 WHERE 的 `UPDATE` / `DELETE` | `rollback_kind=auto`（执行时由 binlog 反解） |
| `DROP INDEX` | `rollback_kind=auto`；其余 `DROP` 为 `manual` |
| 请求 SQL 大小 > `sql_change_max_sql_bytes`（默认 256KB） | 拒绝（422），提示拆分或走人工流程 |

> sqlglot 只做解析与预审；**DML 的回滚值以 binlog before image 为唯一事实源**，绝不以静态解析推断。

- 规范化与 hash（沿用现有实现）：`sqlglot.parse(sql, read="mysql")` 后按 `";\n"` 拼接各语句的 `stmt.sql(dialect="mysql")`，去首尾空白后 sha256；解析失败回退纯空白归一（仅作 hash 工具兜底，建单校验仍拒绝解析失败）。
- 校验结果（`sql_hash` / `statement_type` / `tables` / `rollback_kind`）在创建时快照落库；**`sql_text` / `sql_hash` / `rollback_kind` / `sql_scope` 创建后不可修改**。需要改 SQL 只能取消后新建（或新建关联单）。
- `rollback_kind=manual` 时建单必须填写 `rollback_sql`（非空），否则 422。
- 提供无状态校验端点 `POST /api/v1/sql-changes/validate`（权限 `sql_change:create`）供前端实时展示校验结论（不落库）。

### 6.2 风险分级（纯函数 `services/sql_change/grading.py`）

| 规则 | 输出 |
|---|---|
| `rollback_kind == 'manual'`（不可逆 DDL / 无法自动生成回滚） | `high` |
| 其余可逆 DDL 与带有效 WHERE 的 DML | `medium` |
| 不设 `low` | SQL 变更无只读场景（只读查询不走本模块） |

- 风险等级创建时计算并落库，只升不降（实际仅创建时计算一次）；
- `high` 强制要求人工回滚方案（校验器已保证）并在前端标红提示审批人重点审查；`manual` 策略适用于不可逆场景、PolarDB 或 DBA 自行执行场景（策略校验见 §7.2 / §8.2）。

### 6.3 审批规则

- **默认全部需审批**：建单进入 `pending_approval` 并创建一条 `sql_change_approvals`（`approval_type='risk'`、`required_permission='sql_change:approve'`、`requested_by=NULL`）。配置 `sql_change_auto_approve_risk_levels`（默认空）可放开指定风险等级自动放行（写 `status_changed` 事件，`actor_type=system`）。
- **单级或签**：任意拥有 `sql_change:approve` 权限的用户可执行同意/拒绝；审批列表按权限过滤。
- **禁止自批**：审批人不得是该变更创建人（`creator_id`），`is_superuser` 除外。
- 审批动作与状态迁移、审批记录更新、`sql_change_events` 写入在同一事务中完成；审批记录不可修改；
- 拒绝 → 状态 `rejected`（终态），同事务取消其余 pending 审批；
- 审批通过后 SQL 与人工回滚方案即冻结（审批对象），执行 SQL 必须与 `sql_hash` 一致（见 §7.4）；
- **与工单/变更模块无第二套审批**：本模块审批即唯一审批；旧 SQL 工单路径停止新单，不存在双审批。

---

## 7. 执行配置、预检与下发

### 7.1 角色分离

| 角色 | 动作 | 接口 |
|---|---|---|
| 提单人（开发/测试） | 提交 SQL 变更、查看校验结果与进度、查看/下载回滚材料 | `POST /sql-changes`、`GET /sql-changes/{id}` |
| 审批人（DBA/架构师等持 `sql_change:approve`） | 查看完整 SQL、校验结论、回滚方案后审批 | `POST /sql-change-approvals/{id}/approve\|reject` |
| 执行人（运维，持 `sql_change:dispatch`） | 配置目标 DB/库名/账号/凭据引用、发起预检、选择策略与 runbook 下发、manual 策略登记结果 | `PUT /{id}/targets`、`POST /{id}/prechecks`、`POST /{id}/dispatch`、`POST /{id}/manual-result` |
| runner | 执行 sql-exec 入口脚本并回传机器可读日志行 | Kafka `job-dispatch` / `job-events` |

### 7.2 执行目标与策略配置

- 目标维护仅在 `approved` 状态允许（`PUT /api/v1/sql-changes/{id}/targets` 全量替换式提交）；写入前校验：
  - `resource_id` 必须在 CMDB 存在且未删除，属于数据库类资源（由模型 code/`engine` 字段判定，具体模型清单配置化 `sql_change_db_model_codes`，未配置时按 model_code 含 `mysql`/`rds`/`polar` 等规则兜底并在错误信息提示）；
  - `db_name` / `db_user` 非空；
  - `credential_name` 必须在 `credentials` 中存在、启用且 `kind='db_password'`（拼错名字/拿错类型当场 422）；平台不接收、不存储明文密码；
  - 可重复配置多个目标（同一 `resource_id + db_name` 去重），其余目标共享同一 SQL 单；
  - `gateway_name` 可选：为空时按 `job_gateways`（v35 按 VPC）自动选路；非空时校验网关存在且启用。
- `ddl_strategy` 校验：
  - 枚举 `direct` \| `ptosc` \| `ghost` \| `manual`；
  - 目标含 PolarDB（模型 code 含 `polar`）时拒绝 `ptosc`/`ghost`（官方建议内核并行 DDL / 秒级加列，沿用现有 `_assert_engine_supports_strategy` 逻辑）；
  - `ptosc`/`ghost` 仅允许 DDL 语句；`manual` 允许作为不可逆/人工执行的兜底；
  - 策略可在 `approved` 状态多次修改（每次写 `targets_updated` 事件），进入 `executing` 后冻结。
- 目标与策略配置不属于审批对象（SQL 文本与人工回滚方案才是审批对象），但每次变更都写时间线留痕。

### 7.3 前置预检与结果

预检分两级，共用同一份只读预检脚本（runbook 名建议 `sql-precheck`，由配置 `sql_change_precheck_runbook_id` 指定）：

| 级别 | 时机 | 作用 |
|---|---|---|
| **前置预检** | dispatch 之前单独发起只读 job execution（`purpose=precheck`） | 提前暴露“该库无法自动回滚 / 大表不可 direct / 版本不兼容”，结果回写本单支撑策略选择 |
| **执行复检** | sql-exec 入口脚本的 precheck 阶段 | 防配置漂移（执行前一刻再确认一次） |

检查项（MySQL 8.0 专项，结果 JSON 回传）：

| 检查 | 通过条件 | 不满足时 |
|---|---|---|
| `SELECT VERSION()` | 命中已验证支持矩阵（当前以 8.0 为主） | 未验证版本 → 告警但可降级快照/人工 |
| `binlog_format` | 必须 `ROW` | 硬失败（无法反解） |
| `binlog_row_image` | 必须 `FULL` | 硬失败（DELETE→INSERT 会缺列） |
| `binlog_row_metadata`（8.0 默认 MINIMAL） | `FULL` 最佳；`MINIMAL` → 用 information_schema 补全列定义 | 降级：靠元数据补全 |
| `binlog_transaction_compression`（8.0.20+ 默认 OFF） | 建议 `OFF` | 开启时需解析库支持压缩事件，否则拒绝自动回滚 |
| `binlog_expire_logs_seconds`（8.0 变量名，勿用 5.7 `expire_logs_days`） | ≥ 回滚窗口（默认 7 天） | 回滚窗口内 binlog 可能已被清理 → 快照兜底 |
| 复制权限 | `REPLICATION SLAVE` + `REPLICATION CLIENT` | 无权限 → 快照路线 |
| 连接驱动依赖 | 认证插件为 `caching_sha2_password` 时 runner 需 `cryptography` | 缺依赖 → 连接直接失败，镜像需预装 |
| 大表判定 | `information_schema.tables` 行数/数据体积未超阈值（默认 100 万行 / 10GB） | 拒绝 `direct`，要求改选在线 DDL 策略或 `manual` |

- 预检结果落 `sql_change_prechecks`（历史）+ 回写 `sql_change_requests.precheck_status` / `precheck_result`（最新摘要）；
- 预检作为**独立 execution** 运行，关联 `sql_change_executions(purpose='precheck')`；控制面在 job-events 终态回调中解析 `::bingops-result::` 行并回写（见 §7.5 / §9），不依赖前端轮询；
- 同一变更同时只允许一个运行中的预检（`precheck_status='running'` 时再次发起返回 409）；运行中预检或执行期间禁止下发；
- 下发门禁：
  - `sql_change_require_precheck=true`（默认 false，预检能力就绪后建议开启）且 `precheck_status='not_run'` → 对 `direct/ptosc/ghost` 拒绝下发（422 提示先预检）；`manual` 不要求预检；
  - `precheck_status='blocked'`（存在硬失败）→ 对 `direct/ptosc/ghost` 拒绝下发（422 并带出硬失败项）；可改用 `manual`（人工执行 + 人工回滚方案）；**不提供绕过开关**：硬失败下仅 `manual` 策略可下发/登记，避免“自动回滚不可用却仍自动执行”；
  - 预检的 `big_table` 判定拒绝 `direct` 时，需改选 `ptosc`/`ghost`/`manual`。

### 7.4 下发（`POST /api/v1/sql-changes/{id}/dispatch`）

前置校验（事务内锁定变更行）：

1. 状态必须为 `approved`；`change_kind` 不限（回滚单走同一流程）；
2. 无活跃关联 execution（预检 running 或主执行 running 均拒绝 409）；同一变更同一时刻只允许一个进行中的 execution；
3. 必填 `runbook_id`（sql-exec，建议统一 `sql-*` 命名前缀，前端默认预选 `sql-exec`）、`code_ref`（按 `job_service.requires_code_ref(runbook.exec_type)` 判定必填）；目标配置以 `PUT /targets` 保存的 `sql_change_targets` 为准（dispatch 请求不重复传目标；如请求携带 targets 必须与已保存完全一致，否则 422 提示先更新目标配置）；
4. **重贴 SQL**（`sql_text` 或别名 `change_sql`）：
   - 必须提供且非空；
   - 重新计算 `validation.sql_hash_of` 与 `sql_change_requests.sql_hash` 比对，不一致 → 422（“变更 SQL 与审批版本不一致，请重新提交审批后再下发”）；
5. 策略合法性 + 引擎适配 + 预检门禁（见 §7.2/§7.3）；
6. 目标资源校验：存在、状态有效（与 job_service 目标校验一致）、无并发锁冲突（`job_service` 统一校验，冲突 409）；
7. 封禁窗口：由 `job_service.create_execution` 校验，命中返回 409（本模块不重复实现）；
8. 参数构造：
   - `params`：`change_sql`（或 `sql`）、`ddl_strategy`、`db_name`、`db_user`、以及 ptosc/ghost 工具参数（表名、chunk-size、max-lag 等；`--no-drop-old-table` 等强制参数由服务层注入/校验，入口脚本自校验）；
   - `secrets`：`{DB_PASSWORD: credential_name}`（值可为 `credentials.name`，由 `job_service` 按凭证目录展开为 Vault 路径；`sql-exec` runbook 的 `secrets_schema` 必须声明 `DB_PASSWORD`（`required:true`、`kind:"db_password"`））；
   - **SQL 传输纪律**：`change_sql` 只经 environment / extra-vars / stdin 传递，**禁止字符串插值进 shell 命令**（防引号/换行转义与注入）。
9. `ddl_strategy='manual'` 特例：不创建 job execution，不调用 `job_service`，保持 `approved` 等待执行人线下执行后调用 `POST /{id}/manual-result` 登记；
10. 创建 execution 成功后：写 `sql_change_executions(purpose='execute')`、`status='executing'`、`dispatched_at=now()`、`sql_change_events`；下发失败（job_service 抛异常）不改主状态（仍 `approved`），错误透传调用方；若 execution 已创建但 runner 失败，由终态回写落 `failed`。

### 7.5 结果回写通道（`::bingops-result::`）

runner 不回写业务表、无 result 字段；结构化结果通过**机器可读日志行**回传，约定不变：

```text
::bingops-result::{"phase":"precheck","ok":true,"version":"8.0.36","binlog_format":"ROW",...}
::bingops-result::{"phase":"rollback","seq":1,"total":3,"hash":"sha256:...","sql":"UPDATE ..."}
```

- **上游传递约束**：
  - runner v29 起为**扁平单步**：一个 runbook = 一个步骤，无跨步传值；「四阶段」（precheck 探测 → 记录 binlog 位点 → 执行 `change_sql` → 反解回滚 SQL）必须在**同一个 `sql-exec` 入口脚本内部**完成，控制面 `job_steps` 只看到 1 个 `step_key`（阶段边界靠日志段落/结果行体现）；
  - `job_step_logs.line` 为 `Text` 无长度限制，但 `docs/task-system-design.md` 声称的 90 天 purge **尚未实现**（全仓无清理任务）；启用本模块前需补定时清理（`tasks/sql_change/reconciler.py` 或独立清理任务）；
  - runner 镜像当前缺三类依赖，必须补齐：① Python `pymysql` / `mysql-replication` / `cryptography`；② SQL 客户端 `mysql-client`（现代码镜像只有 git/ssh/unzip/curl）；③ ansible 若走 `community.mysql` collection 需显式安装（当前无任何 galaxy/collections 安装）。
- **大对象必须分段，不得只回传引用**：① runner 临时目录在 execution 结束时 `rmtree`，回传文件路径立即失效；② 控制面拿不到全文就无法写 OSS。
- **三级分级回传**：

| 大小 | 回传方式 | 落点 |
|---|---|---|
| ≤64KB | 单行 `::bingops-result::{json}` | 直接写 `sql_change_requests.rollback_sql` 字段；OSS 启用时同步归档 artifact（`kind='rollback_sql'`） |
| 64KB ~ 2MB | 分段多行（`seq/total/hash`，每段 ≤32KB） | 控制面拼接 + sha256 校验；写 asset artifact（`rollback_sql`），字段 `rollback_sql` 置空并在详情返回 artifact 下载入口 |
| >2MB | **不生成自动回滚** | `rollback_kind='manual'` + 事件/提示“变更范围过大，请人工准备回滚方案或分批执行” |

上限取 2MB 而非 20MB 的理由：日志行是逐条 Kafka 事件（`job-events` 的 step-log），20MB 意味着 600+ 条消息，既拖慢回流又撑大 `job_step_logs`；2MB 已覆盖数万行变更，再大应分批执行。

> **runner 不写 OSS**：附件桶凭据只在控制面（`BINGOPS_OSS_*`），runner 无凭据且不应持有（否则产生“桶里有对象、库里无记录”的孤儿并扩大攻击面）。大对象正确链路：**runner 回传文本 → 控制面拼接后自己写 OSS**。超出 2MB 的增强（S4 之后可选）：dispatch 时控制面签发**预签名 PUT URL**（限单对象键、限时限大小），runner 执行完直接 PUT 回滚 SQL（不持有长期凭据），前提是 runner 可出网到 OSS endpoint；文件化不改变传输入限（“runner → 控制面”仍只能走日志行 Kafka）。

- **解析与回写触发点**：控制面在 job-events 终态钩子（`tasks/jobs/event_consumer.py` 的 `_finalize_execution` 完成后调用 `services/sql_change/result_parser.on_execution_finished`）解析该 execution 关联步骤的全部 `job_step_logs`，按 `purpose` 分发：
  - `purpose=precheck`：写 `sql_change_prechecks` + 更新请求 `precheck_status`/`precheck_result`；`precheck_status` 从 `running` 更新为 `passed`/`blocked`；写事件 `precheck_finished`；
  - `purpose=execute`：解析 rollback 行/分段（校验 `seq/total/hash`；缺片/校验失败按 `failed`/manual 降级并记录事件）；写 `rollback_sql` / `rollback_kind` / `rollback_source` / `snapshot_ref` / artifact；更新状态 `completed` 或 `failed`；写事件 `execution_finished` / `rollback_generated` / `artifact_written`；若是 `change_kind='rollback'` 且成功，联动原单 `completed → rolled_back` 并写原单事件；
  - **幂等**：先查 `sql_change_executions.result_parsed_at`，非空直接返回；解析与回写在同一事务内锁变更行并置 `result_parsed_at`；重复事件（Kafka at-least-once / 重推）不会重复写产物或状态；
- 预检/执行结果归属均在控制面；前端不得轮询 job 日志自行解析（容易漏）。

### 7.6 manual 策略与失败/对账

- `ddl_strategy='manual'`：审批通过后由 DBA 线下执行；执行人调用 `POST /api/v1/sql-changes/{id}/manual-result`（`sql_change:dispatch`）提交 `{result: completed|failed, snapshot_ref?, comment}`：
  - `completed` → 状态 `completed`、`finished_at=now()`、写事件；若原单是 rollback 单且成功同样联动原单 `rolled_back`；
  - `failed` → 状态 `failed`；
  - 可先通过 `POST /api/v1/sql-changes/{id}/artifacts` 上传快照/人工材料（`kind=snapshot`）。
- 执行终态对账 `tasks/sql_change/reconciler.py`（幂等、可定时）：
  - 扫描 `status='executing'` 但关联 `job_executions` 已终态且 `result_parsed_at IS NULL` 的变更，补跑 result_parser（防 job-events 丢失/消费失败）；
  - 扫描 `precheck_status='running'` 但预检 execution 已终态的变更，补写预检结果；
  - 超时兜底：execution 长时间无终态事件按 job 系统超时/取消流程处理，不自行伪造成功。

---

## 8. 回滚机制与引擎适配

### 8.1 回滚能力矩阵

**DML（MySQL 系列，binlog 反解）**

| 正向 | 反向生成 | 依据 |
|---|---|---|
| `INSERT` | `DELETE WHERE pk IN (...)` | after image 主键 |
| `UPDATE` | `UPDATE ... SET 旧值 WHERE pk` | **before image**（含触发器/级联连带修改） |
| `DELETE` | `INSERT ... VALUES (完整旧行)` | before image 全列 |

**DDL（按可逆性三档）**

| DDL | 回滚 | 自动 |
|---|---|---|
| `CREATE TABLE` | `DROP TABLE` | ✅ |
| `CREATE INDEX` | `DROP INDEX` | ✅ |
| `ADD COLUMN` | `DROP COLUMN` | ⚠️ 结构可逆，但变更后已写入该列的数据会丢，需人工确认 |
| `RENAME TABLE` | 反向 RENAME | ✅（sqlglot 解析为 Command，当前保守落 `manual`，复查后放开） |
| `DROP COLUMN` | `ADD COLUMN` 只能恢复结构 | ❌ 数据必须靠执行前快照 |
| `MODIFY COLUMN`（改类型/长度） | — | ❌ 截断/溢出不可逆 |
| `DROP TABLE` / `TRUNCATE` | — | ❌ 只能备份恢复（TRUNCATE 已静态拦截） |

### 8.2 执行方式（`ddl_strategy`）与引擎适配

| 策略 | 适用 | 回滚方式 |
|---|---|---|
| `direct` | 小表直接 DML/DDL | binlog 反解 / AST 逆向 |
| `ptosc` | RDS MySQL / 自建 MySQL 大表 DDL | **保留旧表 + RENAME 回切**（非 binlog 反解） |
| `ghost` | 同上（不依赖触发器） | 同上（从 cut-over 日志取表名映射） |
| `manual` | PolarDB 内核 DDL / DBA 自行执行 | 人工回滚方案；平台不自动执行，登记结果 |

**大表判定（预检/precheck 阶段）**：`SELECT table_rows FROM information_schema.tables` + 数据体积，超阈值（默认 100 万行 / 10GB，配置化）→ 拒绝 `direct`，要求改选在线 DDL 策略或 `manual`。

### 8.3 pt-osc / gh-ost 的引用方式

**平台不内置、不捆绑这两个工具**，只做三件事：

1. **策略声明**：SQL 单 `ddl_strategy=ptosc|ghost`，runbook `sql-exec` 的 params 携带工具参数（表名、chunk-size、max-lag 等）。
2. **参数强制校验**（服务层 + **sql-exec 入口脚本自校验**；runner 核心是通用执行面，不承载 SQL 业务逻辑）：
   - pt-osc 必须带 `--no-drop-old-table`（否则旧表被删，回滚彻底失去依据）；
   - gh-ost 不得启用 `--ok-to-drop-table`，且指定 `--cut-over` 后退保留旧表名映射；
   - 两者都必须声明 `--alter` 与目标表，且与 `sql_text` 语义一致。
3. **回滚生成**：从工具输出中解析旧表名（pt-osc: `_<table>_old`；gh-ost: `_<table>_ghc`/`_del`）→ 生成 `RENAME TABLE <old> TO <table>, <table> TO <tmp>` 回切脚本，写入 `rollback_sql`（`rollback_kind=auto`、`rollback_source=online_ddl`）。

> **工具载体（契约必选其一）**：平台不捆绑，必须明确——① **目标机预装** pt-osc/gh-ost（入口脚本只做调用与解析）；或 ② **runner 镜像内置**（需改 Dockerfile，所有执行节点同步升级）。当前未定，列为 S3/S4 前置条件。
>
> 注意：工具执行期间会产生大量影子表 binlog，**该策略下禁止走 binlog 反解**（否则生成的回滚 SQL 全是影子表噪声）。

### 8.4 PolarDB 的策略差异

| 维度 | PolarDB MySQL 版处理 |
|---|---|
| **大表 DDL** | **不需要 pt-osc/gh-ost**——阿里云官方明确支持**并行 DDL**与**表末尾秒级加列**，内核方式性能远优于第三方拷表工具。`ddl_strategy` 限定 `direct`（内核 DDL）/`manual`，**拒绝 ptosc/ghost** |
| **binlog 反解** | DMS 对 PolarDB MySQL 提供“精确备份”（binlog 反解），可行性成立；但**自研 runner 脚本需实测兼容性**（PolarDB binlog 由内核生成，事件细节与开源 MySQL 存在差异），列为待确认项 |
| **兜底** | 拿不准时退“通用备份”（执行前快照受影响行 → 生成恢复脚本），与 PG 同构 |
| **判定依据** | CMDB 目标资源的引擎/型号字段（`model_code`/`engine`）。**待确认：CMDB 是否已录入 PolarDB 模型**（当前 `schema.sql` 未见 polar 相关种子，具体模型清单配置化） |

### 8.5 PostgreSQL（S4，参考 DMS 通用备份）

| 正向 | 自动生成的恢复脚本 |
|---|---|
| `UPDATE` | 执行前快照 → `UPDATE t a SET ... FROM bak b WHERE a.pk=b.pk` |
| `DELETE` | `INSERT INTO t SELECT * FROM bak ON CONFLICT DO NOTHING` |
| `INSERT` | 执行时 `RETURNING pk` → `DELETE WHERE pk IN (...)` |
| DDL | 不可自动，强制人工 + `pg_dump --schema-only` 结构快照 |

### 8.6 回滚执行流程（人工确认，不自动执行）

```
① 原单 completed 且回滚材料可用（rollback_sql 字段或 rollback_sql artifact）
② 运维/提单人选择「发起回滚」→ 创建新的 SQL 变更单（change_kind=rollback，rollback_of_id=原单）
   - sql_text 默认取原单回滚 SQL 全文，重新校验并计算 sql_hash；可修正后提交（修正后按新单审批）
③ 回滚单走完整审批（sql_change:approve，禁止自批）→ approved
④ 执行人配置目标/策略并下发（与普通变更同一流程；可 manual）
⑤ 回滚单 completed → 原单联动 rolled_back；若回滚单 failed → 原单保持 completed，不伪装成功
```

- 回滚不是“一键撤销”：原单已终态时在终态单上直接执行在流程上不成立，故以新建关联回滚单承载独立审批与审计；
- **热表回滚覆盖风险**：回滚会抹掉回滚窗口内合法后续写入 → 发起回滚前界面提示差异，建议停写/维护窗口，或按 `updated_at > 变更时间` 排除（人工方案）。

### 8.7 风险清单

| 风险 | 应对 |
|---|---|
| **热表回滚覆盖** | 回滚前提示差异，建议停写/维护窗口，或按 `updated_at > 变更时间` 排除 |
| binlog 保留期不足 | precheck 校验 `binlog_expire_logs_seconds`；超出 → 快照兜底 |
| 无 REPLICATION 权限 | 退快照路线（与 PG 同构），不影响审批与工单流程 |
| MySQL 8.0 事件兼容 | 引入 binlog 解析前先做版本矩阵验证用例 |
| 大事务回滚 SQL 膨胀 | 三级分级回传（§7.5）：≤64KB 单行 / 64KB~2MB 分段 / >2MB 落 manual；控制面拼接后写 artifact（runner 无 OSS 凭据） |
| 大表直接 DDL 锁表 | precheck 大表判定 → 拒绝 `direct`，要求在线 DDL 策略或 manual |
| 旧工单 SQL 单与模块双轨期 | 明确迁移窗口，新单只走模块；活跃旧单窗口内走完；禁止双审批；清理旧列放 S4（§12） |
| 关键词/注释变化导致 hash 误判 | 规范化基于 sqlglot AST 渲染（去注释/统一空白/统一关键字大小写），并补单测覆盖 |

---

## 9. 执行面契约与前置条件

### 9.1 与 bingops-runner 的契约对齐

| 约束 | 含义 |
|---|---|
| **同平台 job 通道** | SQL 变更执行不另起通道：控制面只通过 `job_service.create_execution` 创建 execution 并投递 `job-dispatch`；runner 回传 `job-events` |
| **扁平单步** | runner v29 起「一个 runbook = 一个步骤」，无步骤编排与跨步传值；四阶段（precheck 探测 → 记录 binlog 位点 → 执行 `sql_text` → 反解回滚 SQL）必须在**同一 `sql-exec` 入口脚本内部**完成，控制面 `job_steps` 只看到 1 个 `step_key`（阶段边界靠日志段落体现） |
| **结果回写通道** | runner 不回写业务表、无 result 字段；结构化结果通过**机器可读日志行** `::bingops-result::{json}` 回传（约定见 §7.5）；已核实 `job_step_logs.line` 为 `Text` 无长度限制，但 90 天 purge 尚未实现，启用前需补定时清理 |
| **依赖内置** | runner 镜像当前缺三类依赖，必须同时补齐：① Python `pymysql` / `mysql-replication` / `cryptography`；② SQL 客户端 `mysql-client`（镜像现只有 git/ssh/unzip/curl）；③ ansible 若走 `community.mysql` collection 需显式安装（当前无任何 galaxy/collections 安装） |
| **DB 直连需 runner 支持** | 跳板（`job_gateways`）只渲染 SSH `ProxyCommand`，**不代理 DB:3306**；且 `run_on=local` 的子进程环境（python/script）**拿不到 targets/connection/gateway，也无跳板钥匙**。因此隧道必须由 **runner 本体** 实现（local 模式按需取钥 + 注入 `GATEWAY_*`，或直接建隧道并改写 `DB_HOST/DB_PORT`），不能寄望“入口脚本自己读 gateway” |
| **信任边界** | runner 不做审批/封禁/RBAC/白名单校验，只要投递 `job-dispatch` 就能执行已注册类型。这是有意设计（Kafka 内网 + 控制面唯一生产者），安全评审需知悉此前提 |

> **跨仓缺口**：`bingops-runner` 仓库目前**没有 SQL 变更相关条目**（无 `sql_text`/`ddl_strategy` 传递约定、无 `sql-exec`/`sql-precheck` 入口约定、无机器可读结果行格式、无镜像依赖与验收口径）。S3 开工前必须先在 runner 仓补契约章节，否则属于“控制面单方面约定”。

### 9.2 跨 VPC 的 DB 通道（网关隧道）

`job_gateways` 当前只把 gateway 渲染成 ansible 的 `ProxyCommand`，**不代理数据库端口**。跨 VPC 场景下把网关扩展为 **TCP 隧道网关**（SSH 天然支持 `-L`）：

```text
runner 本体（不是入口脚本！）
  ├─ local 模式且需要连 DB 时：按 targets[].gateway 取跳板钥（Vault）
  ├─ ssh -i <gw_key> -N -L 127.0.0.1:{临时端口}:{db_host}:3306 user@gateway
  ├─ 向子进程注入 DB_HOST=127.0.0.1 / DB_PORT={临时端口}（或 GATEWAY_*）
  └─ job 结束销毁隧道
```

**实现方必须是 runner**：`run_on=local` 的子进程环境不包含 `targets` / `connection` / `gateway`，也不持有跳板钥（钥只在 runner 进程内且仅在 `run_on=target` 时取出）。指望“入口脚本自己读 gateway 建隧道”不成立。

| 要点 | 说明 |
|---|---|
| 控制面 | **零改动**——gateway 随 `targets[]` 快照下发；`sql_change_targets.gateway_name` 为空时按 VPC 自动选路，显式指定时透传给 job_service |
| runner | 新增 local 模式取钥 + 隧道助手，生命周期绑 job |
| 跳板机前提 | `AllowTcpForwarding yes`（加固配置可能关闭，需预检） |
| 进程清理 | 必须 `ExitOnForwardFailure` + `trap` 清理；否则 step 超时 `proc.kill()` 后残留隧道与端口 |
| 超时 | 反解可能分钟级，runbook 的 `timeout_sec` 需显式调大（缺省 600 会误杀） |

**降级链（逐级退）**：直连 → 网关 TCP 隧道 → 在能连 DB 的主机跑 `mysqlbinlog --read-from-remote-server` 拉取后回传解析 → 执行前快照 / 人工回滚。最后一级任何环境可走，是保底路径。

> **交互澄清**：网关选路是**平台内部行为**（按 target 的 `vpc_id` 自动匹配，v35 起），**不进入 SQL 提单表单**；只有自动选路失败时运维才在目标配置里显式指定 `gateway_name`（兜底手段）。同理，`sql-exec` runbook 是**建一次、所有 SQL 单复用**，不是每张单编写；前端在 SQL 下发弹窗默认预选 `sql-exec`（建议 runbook 统一 `sql-*` 命名前缀以利于筛选）。

### 9.3 实现级约束（不做就会踩坑）

1. **SQL 传输不拼 shell**：ansible 路径下 params 会同时作为 extra-vars 与 task environment；含引号/换行的 SQL 拼进命令行必然踩转义与注入。**约定：`sql_text` 只经 environment 或 stdin 传递**，禁止字符串插值进 shell 命令。
2. **结果解析触发点**：预检/主执行都是独立 execution，控制面在 job-events 终态回调里解析 `::bingops-result::` 行并回写本模块；不要让前端轮询解析（容易漏）。解析需在事务内先检查 `result_parsed_at` 保证幂等。
3. **runner 不写 OSS**：附件桶凭据只在控制面（`BINGOPS_OSS_*`）；大对象由控制面拼接后写 OSS（§7.5）。
4. **入口脚本自校验**：pt-osc/gh-ost 参数、大表阈值、binlog 前置条件必须在入口脚本内再校验一次（服务层校验防错配，脚本校验防漂移）；runner 核心不承载 SQL 业务逻辑。

### 9.4 前置条件与待确认项

**方案前提（五项都满足才能开工 S3，任一不满足 → 退快照/人工）**：

| # | 前提 | 当前状态 |
|---|---|---|
| 1 | **runner 能到达目标 DB:3306**（直连或经网关隧道，见 §9.2） | 待实测 |
| 2 | MySQL 可提供 `REPLICATION SLAVE/CLIENT` 账号 | 待确认 |
| 3 | **跳板钥在 `run_on=local` 模式可达**——当前 local 子进程只有 `os.environ + params + secrets`，拿不到 targets/gateway/跳板钥，**需 runner 改造**（注入 `GATEWAY_*` 环境变量或由 runner 代建隧道） | ❌ 当前不可达 |
| 4 | **runner 镜像补齐依赖**：`pymysql` / `mysql-replication` / `cryptography`；外加 `mysql-client` 或 `community.mysql` collection（现镜像只有 git/ssh/unzip/curl，ansible 也无该 collection） | ❌ 均缺失 |
| 5 | **大对象回传方式已定义**（§7.5）：三级分级（单行 / 分段 / manual），上限 2MB | ✅ 已定义 |

**其余待确认项**：

6. CMDB 是否已录入 PolarDB 模型（§8.4 引擎判定依据）；具体数据库模型清单（用于 `sql_change_db_model_codes` 与前端目标选择器过滤）；
7. **RDS/PolarDB 模型是否采集 `vpc_id`**（网关选路依据，否则 dispatch 需显式传 `gateway_name`）；
8. `pt-osc`/`gh-ost` 采用“目标机预装”还是“镜像内置”（§8.3）；
9. PolarDB binlog 与开源解析工具的兼容性实测；
10. `sql-exec` / `sql-precheck` runbook 的落地方式（runbook 由平台预置还是运维手工建；`sql_change_precheck_runbook_id` 配置值）。

---

## 10. API 设计

前缀 `/api/v1`，成功响应沿用 `success_response / paginated_response` 统一信封，错误沿用 `BingOpsError` 异常体系；权限码见 §11.1。

### 10.1 SQL 变更单

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/sql-changes` | `sql_change:create` | 创建变更：标题/描述/sql_scope/sql_text/人工回滚方案（`rollback_sql`，manual 时必填）/business_app_id；执行静态校验、风险分级、计算 hash、创建 pending 审批；返回详情。回滚单请走 `POST /{id}/rollback-requests` |
| POST | `/api/v1/sql-changes/validate` | `sql_change:create` | 无状态校验预检（输入 sql_text/sql_scope，返回 statement_type/tables/rollback_kind/risk_level/errors，不落库）；实现时注意注册在 `/{change_id}` 之前 |
| GET | `/api/v1/sql-changes` | `sql_change:list` | 分页列表；过滤 status/change_kind/risk_level/rollback_kind/ddl_strategy/business_app_id/creator_id/target_resource_id/时间窗/keyword（单号/标题/表名） |
| GET | `/api/v1/sql-changes/{change_id}` | `sql_change:list` | 详情：基础信息、校验快照、回滚方案/产物、目标配置、预检历史、审批记录、执行关联（含 job 状态/日志入口）、事件时间线、关联回滚单 |
| POST | `/api/v1/sql-changes/{change_id}/cancel` | `sql_change:cancel`（创建人或管理） | 取消（仅 `pending_approval` / `approved` 且无活跃 execution） |
| GET | `/api/v1/sql-changes/stats` | `sql_change:list` | 统计（管理视角，见 §11.4） |

### 10.2 审批

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/v1/sql-change-approvals` | `sql_change:list` | 待审/历史列表（按 `status/change_id` 过滤；待审列表按用户 `required_permission` 过滤） |
| POST | `/api/v1/sql-change-approvals/{approval_id}/approve` | 任务 `required_permission` | 同意（body `{comment}`），禁止自批；通过与状态迁移同事务 |
| POST | `/api/v1/sql-change-approvals/{approval_id}/reject` | 任务 `required_permission` | 拒绝（body `{comment}`）；状态转 `rejected` |

### 10.3 目标配置、预检与执行

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| PUT | `/api/v1/sql-changes/{change_id}/targets` | `sql_change:update` | 全量保存执行目标配置（`targets: [{resource_id, db_name, db_user, credential_name, gateway_name?}]` + `ddl_strategy`）；仅 `approved` 可维护 |
| POST | `/api/v1/sql-changes/{change_id}/prechecks` | `sql_change:dispatch` | 发起前置只读预检 job（使用 `sql_change_precheck_runbook_id`）；创建 link + `precheck_status=running`；返回 execution_id |
| POST | `/api/v1/sql-changes/{change_id}/dispatch` | `sql_change:dispatch` | 下发主执行（body：`runbook_id`、`code_ref`、`sql_text` 重贴、tool params；目标与策略沿用 `PUT /targets` 已保存配置）；hash 比对 + 预检/策略/封禁/并发校验通过后经 `job_service` 创建 execution |
| POST | `/api/v1/sql-changes/{change_id}/manual-result` | `sql_change:dispatch` | 仅 `ddl_strategy=manual`：登记线下执行结果（body `{result: completed\|failed, snapshot_ref?, comment?}`） |

### 10.4 回滚与产物

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v1/sql-changes/{change_id}/rollback-requests` | `sql_change:rollback` | 基于原单回滚材料创建回滚单（返回新单详情）；仅原单 `change_kind='change'` 且 `completed` 且回滚材料可用 |
| POST | `/api/v1/sql-changes/{change_id}/artifacts` | `sql_change:update` | 上传人工产物（`multipart/form-data`，字段名 `file`；`kind ∈ snapshot/source_sql/precheck_report`；不支持手工伪造 `rollback_sql`） |
| GET | `/api/v1/sql-changes/{change_id}/artifacts/{artifact_id}/download` | `sql_change:list` | 平台代理下载（**二进制流，不走统一信封**；OSS 未启用返 503）；前端必须 `fetch + blob` 携带 Authorization，不得 `<a href>` 直链 |

### 10.5 详情响应结构（示意）

```json
{
  "id": 12,
  "change_no": "SQL-00000012",
  "change_kind": "change",
  "status": "approved",
  "risk_level": "high",
  "sql_scope": "both",
  "sql_text": "ALTER TABLE orders ADD COLUMN remark VARCHAR(255) NULL",
  "sql_hash": "…",
  "statement_type": "alter",
  "tables": ["orders"],
  "rollback_kind": "auto",
  "rollback_sql": "ALTER TABLE orders DROP COLUMN remark",
  "rollback_source": null,
  "ddl_strategy": "direct",
  "precheck_status": "passed",
  "precheck_result": {"engine": "mysql", "version": "8.0.36", "big_table": false, "hard_failed": false},
  "targets": [{"resource_id": 31, "db_name": "shop", "db_user": "sqlbot", "credential_name": "prod-db-sqlbot", "gateway_name": null}],
  "approvals": [{"id": 5, "status": "approved", "decided_by": 2, "comment": "ok"}],
  "prechecks": [{"id": 3, "ok": true, "result": {"binlog_format": "ROW"}, "execution_id": 88}],
  "executions": [{"purpose": "precheck", "execution_id": 88, "result_parsed_at": "…"}],
  "artifacts": [{"id": 7, "kind": "rollback_sql", "filename": "rollback.sql", "size": 1024}],
  "rollback_of_id": null,
  "rollback_requests": [],
  "events": [{"action": "approved", "actor_type": "user", "actor_id": 2, "created_at": "…"}],
  "created_at": "…"
}
```

### 10.6 错误语义

| 响应 | 场景 | 前端动作 |
|---|---|---|
| 422 | 高危语法 / 语句数超限 / 无有效 WHERE / scope 不符 / manual 缺回滚方案 / hash 不一致 / 预检硬失败禁止自动策略 / 凭据条目非法 / 策略与引擎不匹配 | 原样展示 `message`（已含具体原因与规则名/字段） |
| 409 | 审批/下发并发冲突 / 已有活跃 execution / 预检运行中 / 封禁窗口命中 / 目标并发锁冲突 | 展示冲突原因与持有者；刷新详情 |
| 403 | 无权限 / 自批 / 非状态允许操作 | 展示权限或状态原因 |
| 404 | 变更单/目标/产物不存在 | 提示并返回列表 |
| 502 | OSS 或外部服务失败（已带错误码与 request_id） | 展示“存储/外部服务异常”并附 message |
| 503 | OSS 未启用（artifact 上传/下载）或预检 runbook 未配置 | 提示联系管理员开启开关/配置 |

---

## 11. 权限、通知、管理与前端入口

### 11.1 新增权限码（init_data.py / schema.sql）

| 权限码 | 说明 | 默认预置角色 |
|---|---|---|
| `sql_change:list` | 查看列表/详情/时间线/审批记录/产物下载/统计 | admin、operator、viewer、auditor |
| `sql_change:create` | 提交 SQL 变更、无状态校验预检 | admin、operator |
| `sql_change:update` | 维护执行目标/策略、上传人工产物 | admin、operator |
| `sql_change:cancel` | 取消本人提交的未执行变更 | admin、operator |
| `sql_change:approve` | 审批 SQL 变更（风险审批） | admin、operator |
| `sql_change:dispatch` | 发起预检、下发执行、manual 策略登记结果 | admin、operator |
| `sql_change:rollback` | 基于已完成变更创建回滚单 | admin、operator |
| `sql_change:manage` | 管理操作（强制取消/归档、数据修复脚本入口） | admin |

- 任意拥有 `sql_change:approve` 权限码的用户均可审批（或签），**禁止自批**（创建人；`is_superuser` 除外）；不硬编码新的全局角色名；
- 已有环境角色需 `sql_change:approve`/`dispatch` 时在角色管理界面手工勾选（init_data 的角色授权是总量幂等，重跑不会补入新码，与 v38 附件同规则）；
- 可选：为 `ai_agent` 角色授予 `sql_change:list`（只读，供外部 Agent 经 MCP 查询，见 §12.5）。

### 11.2 飞书私聊通知

复用 `core/feishu_bot.py` 私聊卡片，发送采用事务提交后 fire-and-forget，失败仅记日志不阻断主流程；收件人 `users.feishu_open_id` 为空跳过并留日志。

| 触发点 | 收件人 | 说明 |
|---|---|---|
| 创建待审批 | 审批人池（拥有 `sql_change:approve` 且绑定飞书的活跃用户，受 `sql_change_notify_approvers` 开关控制） | 默认关闭防打扰；卡片含单号/风险/库表摘要，不携带完整 SQL 正文（敏感信息最小化） |
| 审批通过/拒绝 | 创建人 | 带审批意见与跳转按钮 |
| 预检完成（passed/blocked） | 发起人/创建人 | 硬失败项摘要 |
| 下发执行终态（completed/failed） | 创建人 + 目标配置操作人 | 成功附回滚材料可用性（auto/manual） |
| 回滚单创建/完成 | 原单创建人 | 原单已回滚提醒 |
| 取消 | 创建人/审批人 | 可选 |

配置：`BINGOPS_SQL_CHANGE_NOTIFY_ENABLED`（默认 false，fail-safe）、`BINGOPS_SQL_CHANGE_NOTIFY_WEB_BASE_URL`（详情页基址，用于跳转按钮）、`BINGOPS_SQL_CHANGE_NOTIFY_APPROVERS`（默认 false）。

### 11.3 前端入口与交互规范

前端导航新增独立「SQL 变更」菜单（不再挂在工单列表 Tab 下）；原工单目录中 `requires_sql` 事项迁移窗口后下线/跳转引导。

#### 字段映射

| 字段 | 出现位置 | 控件 | 约束 |
|---|---|---|---|
| `sql_scope` | 新建页 | 下拉 dml/ddl/both（默认 both；从“数据订正”快捷入口进入时可预选 dml） | 服务端校验器强制 |
| `sql_text` | 新建页 | 代码编辑器（Monaco，MySQL 高亮 + 行号） | 必填；服务端做 §6.1 校验；前端只做非空，可选调用 `/validate` 实时展示语句类型/表/可逆性/风险 |
| `rollback_sql` | 新建页（仅当 `/validate` 返回 `rollback_kind=manual` 或选 manual 策略时）、审批页/详情页只读 | 代码编辑器 / 只读展示 | `manual` 时必填；`auto` 时由系统执行后生成 |
| `ddl_strategy` | 目标配置/下发弹窗 | 下拉 direct / ptosc / ghost / manual | PolarDB 目标只能选 direct/manual；预检大表判定后禁选 direct；manual 提示“平台不自动执行，线下执行后登记结果” |
| `sql_hash` | 前端不展示 | — | 下发时重贴 SQL，服务端比对，不一致 → 422 |
| 预检结果 | 详情页、下发弹窗提示区 | 键值表 + 警告/硬失败条 | 硬失败项（binlog 非 ROW / row_image 非 FULL / 大表）→ 禁用自动策略提交并展示原因 |
| `targets` | 目标配置/下发弹窗 | 目标 DB 资源选择器（限 DB 类模型，数据源 CMDB）+ 库名 + db_user + DB 凭据下拉（`GET /api/v1/credentials?kind=db_password`）+ 可选网关 | 凭据只传条目名，绝不出现明文密码框 |

#### 页面交互要求

1. **列表页**：列建议：单号 / 标题 / 类型（变更/回滚）/ 目标库 / 风险等级 / 状态 / 回滚可用性（auto / manual / 未就绪）/ 提交人 / 审批人 / 创建时间；支持状态、风险、策略、时间筛选与关键词（单号/表名）；顶部统计卡片（见 §11.4）。
2. **新建页**：标题* / 描述 / 业务应用（可选，`/cmdb/apps?keyword=`）/ 语句范围 / SQL 编辑区 / 校验结论条 / manual 回滚方案区；提交成功后跳详情页。回滚单入口在详情页而非新建页。
3. **详情页**：
   - SQL 面板双栏：变更 SQL（只读全文 + 复制）与回滚 SQL（字段或 artifact 下载）；
   - 状态进度条 + 校验快照 + 预检结果卡 + 目标配置卡 + 审批记录 + 执行记录（关联 job execution 状态/起止时间/日志跳转）+ 事件时间线；
   - 可发起操作按状态/权限显隐：取消、审批、维护目标/策略、发起预检、下发、manual 登记、发起回滚；
   - 回滚产物若在 artifact，统一显示「下载回滚 SQL」（`fetch` + blob，不能 `<a href>` 直链）；
   - 若当前单为回滚单，显示原单链接与原单状态（`rolled_back`）。
4. **审批页/审批抽屉**：SQL 只读全文（行号 + 语法高亮 + 一键复制）、校验结论（语句类型/影响表/是否无有效 WHERE/可逆性）、回滚方案（auto 展示系统预判路径说明，manual 展示完整人工方案）——**审批人必须能看到完整 SQL 与回滚方案才能点通过**；禁止自批时按钮置灰并提示。
5. **下发弹窗（运维）**：
   - 选 runbook（默认预选 `sql-exec`，数据源 `/api/v1/runbooks`）+ 代码版本（按 `exec_type` 必填规则显隐，与任务执行弹窗同规则）；
   - 确认目标 DB 配置（库名/db_user/凭据条目/可选网关）+ `ddl_strategy`；选 ptosc/ghost 展开工具参数（表名/chunk-size/max-lag）；
   - **重贴 SQL**（`sql_text`）用于 hash 比对；
   - 预检存在硬失败时禁用提交并提示原因；没有预检且配置要求时提示先预检。
6. **下载产物**：必须 `fetch + blob`（同 `docs/ticket-system.md §17.3` 说明）：

```ts
const res = await fetch(att.download_url, { headers: { Authorization: `Bearer ${token}` } });
const blob = await res.blob();
// URL.createObjectURL(blob) + 临时 <a download> 触发保存
```

#### 错误码处理

沿用 §10.6 表格；422 原样展示服务端 message（已含规则名与具体字段），409 展示冲突原因/持有者，502/503 按存储/配置异常提示。

### 11.4 管理与统计

`GET /api/v1/sql-changes/stats?date_from=&date_to=&business_app_id=`（`sql_change:list`）返回结构示意：

```json
{
  "totals": {"total": 84, "pending_approval": 3, "approved": 5, "executing": 1, "completed": 68, "failed": 2, "rolled_back": 1, "rejected": 2, "cancelled": 2},
  "by_risk": [{"risk_level": "high", "total": 21}, {"risk_level": "medium", "total": 63}],
  "by_strategy": [{"ddl_strategy": "direct", "total": 70}, {"ddl_strategy": "ghost", "total": 9}, {"ddl_strategy": "manual", "total": 5}],
  "by_statement_type": [{"statement_type": "update", "total": 40}],
  "rollback": {"auto": 71, "manual": 12, "none": 1},
  "time": {"avg_approval_minutes": 18.4, "avg_execute_minutes": 2.1},
  "by_creator": [{"user_id": 3, "name": "张三", "submitted": 30, "completed": 28}],
  "by_target": [{"resource_id": 31, "name": "prod-mysql-1", "total": 25}],
  "trend": [{"date": "2026-12-01", "created": 4, "completed": 3, "failed": 0}]
}
```

- 口径：审批时长 = `approved_at - created_at`；执行时长 = `finished_at - dispatched_at`（manual 单以登记时间为准）；SQL 层 `extract(epoch ...)` 计算，avg 忽略 NULL；
- 管理提示（可做看板卡）：待审批超时（可按 `pending_approval` 停留时长排序）、高风险/人工回滚单占比、失败原因 Top、按目标库的变更频次。

---

## 12. 与现有模块的集成和迁移

### 12.1 工单模块（ticket）迁移方案

- **停止新单**：S1 起 `create_ticket` 遇到 `catalog_item.requires_sql=true` 或请求携带 `change_sql` 等 SQL 字段 → 422 引导前往「SQL 变更」模块；旧 `ticket_catalog` SQL 事项（数据库DDL/DML变更、数据订正）标记停用/隐藏，前端旧入口改为跳转引导；
- **存量回填**（幂等脚本 `scripts/migrate_legacy_sql_tickets.py`，按 `legacy_ticket_id` 去重，S1 窗口前执行；v43 仅建表与权限种子）：

| 旧工单字段/状态 | 新 SQL 变更字段/状态 |
|---|---|
| `change_sql` | `sql_text`（重新跑校验器计算 `sql_hash`/`statement_type`/`tables`/`rollback_kind`） |
| `sql_hash` / `rollback_sql` / `rollback_kind` / `ddl_strategy` / `snapshot_ref` | 同名字段拷贝（hash 与重算不一致时以重算并记录事件说明） |
| `ticket_catalog.sql_scope` 标记 | `sql_scope`（default both；数据订正→dml） |
| `ticket_type`/标题/描述/创建人/business_app_id | `title` / `description` / `creator_id` / `business_app_id` |
| 工单 `resolved_at` / `closed_at` | `finished_at` |
| `status ∈ resolved/closed` | `completed`（回滚材料按附件情况设为 `rollback_kind`） |
| `status=cancelled` 且 `approval_status=rejected` | `rejected` |
| `status=cancelled` 其他 | `cancelled` |
| `ticket_approvals`（approve/reject 记录） | 写入 `sql_change_approvals`（status decided）+ `sql_change_events`（说明来自旧工单审批） |
| `legacy_ticket_id` | 回填原 ticket id，详情页可显示“旧工单 TK-xxx” |

- **活跃旧单**（`pending_approval` / `open` / `in_progress` 且尚未执行完）：**不自动迁移切状态**；迁移窗口内旧路径保持可读、可审批、可下发（继续走 `dispatch_ticket_job` 的旧 SQL 校验），由运维/创建人在窗口内推进至终态；已结束的旧单可随时跑回填脚本归档；窗口关闭前如仍有遗留，按管理脚本标记归档（不静默丢弃，写 `legacy_ticket_id` 与说明事件）；
- **迁移窗口（双读单写）**：新 SQL 变更只写 `sql_change_*`；SQL 变更列表可增加“旧 SQL 工单（只读）”视图/提示（可选，查询 `tickets` 中带 `change_sql` 的旧单）；同一 SQL 变更禁止双审批（旧单走旧审批，新单走新审批，互不复用）；
- **旧列清理（S4）**：窗口结束且活跃旧单清零后，迁移版本删除 `tickets` 六列与 `ticket_catalog.requires_sql/sql_scope`（先备份/确认无代码引用）：`services/sql_change_service.py`（迁入模块后删除）、`services/ticket_service.py` 中的 SQL 分支、`schemas/ticket.py` / `api/v1/tickets.py` 的 SQL 响应字段、前端旧 SQL 表单；旧工单历史仅保留标题/描述/审批记录；
- **部署顺序**：先执行 v43 迁移、后发新镜像（新增表权限；旧 v39 列保持不动）。

### 12.2 变更管理模块（change）

- **同级独立领域模块**：SQL 变更不并入 `change_requests`（否决 `change_kind='database'`），SQL 单拥有自己的审批与生命周期，不存在“change 审一遍、SQL 再审一遍”的双轨；
- **共享内核**：封禁窗口 `change_freezes` 归属变更管理模块（服务迁入 `services/change/freeze_service.py`），SQL 模块不直接读/写封禁表，仅通过 `job_service.create_execution` 继承 409 门控；目标并发锁、凭据目录、`job_gateways` 同理由 `job_service` 统一处理；
- **协作扩展点（一期不建强耦合）**：若一次发布同时包含常规变更与 SQL 变更，可由变更管理模块后续按需增加 `change_sql_links` 关联表或单号引用；SQL 模块对外提供 `change_no` 与 `business_app_id` 即可，不反向依赖 change 模块；
- 原 `change-management-design.md §13.3` 已同步改为“SQL 变更独立模块 docs/sql-change-design.md”，避免两份文档出现相反设计。

### 12.3 jobs / runner

- 本模块不直接操作目标资源；主执行与预检均经 `job_service.create_execution` 创建 execution；
- `job_executions` 不改表结构，通过 `sql_change_executions` 关联；预检/主执行状态以 `job_executions` 为准，SQL 模块只存业务状态与链接；
- **事件回调挂点**：`tasks/jobs/event_consumer.py` 的 `_finalize_execution` 在 execution 落终态并 commit 后调用 `services/sql_change/result_parser.on_execution_finished(session, execution)`（或在同一 session 事务内以独立 savepoint 处理，避免 SQL 解析失败影响 job 状态落库）；解析幂等由 `result_parsed_at` 保证；
- 跨 VPC DB 隧道与镜像依赖属 runner 改造（§9），控制面零改动；
- runner 仓必须先补 SQL 变更契约章节（§9.1 跨仓缺口）。
- 平台级回滚下线（v37）保持不变：SQL 模块不使用 `job` 的 rollback 能力，回滚走“新建回滚单 + 新 execution”。

### 12.4 凭据目录与网关

- 复用 `credentials`（`kind=db_password`）与 `job_gateways`（v35 VPC 单维度自动选路）：
  - SQL 下发链路把 `credential_name` 写入 `ExecutionCreate.secrets`（`{DB_PASSWORD: name}`），由 `job_service` 按已声明的 `kind` 校验并展开为 Vault 路径——修复旧工单下发链路“只传 params 不传 secrets”的缺口；
  - `sql-exec` runbook 的 `secrets_schema` 必须声明 `DB_PASSWORD`（`required:true`、`kind:"db_password"`，强制走凭据目录并校验类型匹配），否则下发前 422 提示；
  - 网关自动选路失败（目标资源缺 `vpc_id`）时，`sql_change_targets.gateway_name` 可显式兜底。

### 12.5 OSS / 飞书 / RBAC / MCP

- OSS：复用 `core/oss_client.py` 与附件桶前缀；`sql_change_artifacts` 元数据由平台写，下载一律平台代理鉴权（不下发签名 URL）；OSS 未启用时 artifact 上传/下载 503（小回滚 SQL 字段仍可用）；
- 飞书：复用 `core/feishu_bot.py`（§11.2）；
- RBAC：新增 `sql_change:*` 权限码（§11.1），同步 `schema.sql` + `init_data.py`；
- MCP（可选，S4）：新增只读工具 `list_sql_changes`、`get_sql_change_detail`（受 `sql_change:list` 约束，只读不写），供外部 Agent 场景查询变更上下文；平台不引入 LLM。

### 12.6 迁移版本与文档引用

- 迁移编号：**v41 = 变更管理模块**；**v42 = 变更接单增强（轻量提交/CMDB 版本）**；**v43 = SQL 变更模块（本模块）**；后续 v44 清理旧工单 SQL 列；
- S1 实施时同步更新代码中旧文档锚点注释（如 `services/sql_change_service.py` docstring “docs/ticket-system.md §18.4” → 本文档 §6.1），并将旧 §18 链接替换为本文档。

---

## 13. 配置项（新增 Settings，前缀 BINGOPS_）

```text
sql_change_max_sql_bytes                # 输入 SQL 上限（字节），默认 262144（256KB）；超限 422 引导拆分
sql_change_auto_approve_risk_levels     # 可自动放行的风险等级，默认空（全部需审批）；可配 "medium"
sql_change_require_precheck             # 是否强制先预检再下发，默认 false（S3 就绪后建议 true）
sql_change_precheck_runbook_id          # 前置预检只读 runbook ID，0=未配置（预检端点返回 503）
sql_change_db_model_codes               # 允许作为 DB 目标的 CMDB 模型 code，逗号分隔；空=按 model_code 关键字兜底

sql_change_single_result_max_kb         # 单行回传上限，默认 64
sql_change_chunk_max_kb                 # 分段单段上限，默认 32
sql_change_total_result_max_kb          # 自动回滚文本总上限，默认 2048；超出转 manual

sql_change_big_table_rows               # 大表行数阈值，默认 1000000
sql_change_big_table_gb                 # 大表体积阈值，默认 10
sql_change_binlog_retention_days        # 预检要求 binlog 保留天数，默认 7
sql_change_artifact_max_mb              # 人工产物附件单文件上限，默认 20

sql_change_notify_enabled               # 飞书通知总闸，默认 false
sql_change_notify_web_base_url          # 前端 SQL 变更详情页基址
sql_change_notify_approvers             # 待审批是否主动私聊审批人池，默认 false（防打扰）
```

所有配置同步写入 `core/config.py` 与 `.env.example`；启动/加载校验：数值为正，`chunk_max_kb < single_result_max_kb`，`single_result_max_kb * 1024 <= total_result_max_kb * 1024`，`auto_approve_risk_levels` 仅允许 `medium`/`high`（`low` 不存在）。

---

## 14. 自监控、可靠性与并发

### 14.1 并发与幂等

- 状态迁移、审批通过/拒绝、下发、manual-result、取消、回滚单联动：事务内 `SELECT ... FOR UPDATE` 锁定 `sql_change_requests` 行；
- 审批：部分唯一索引保证同一变更同一 `approval_type` 仅一个 pending；重复决策返回 409/422；
- 执行：同一变更同一时刻仅允许一个活跃关联 execution（预检或主执行）；`sql_change_executions` 以 `UNIQUE(change_id, execution_id)` 防重复挂接；
- 结果解析：`result_parsed_at` 非空即 no-op；分段拼接校验 `seq/total/hash`，缺片或 hash 不符时不写半成品；
- 对账任务 `tasks/sql_change/reconciler.py`：幂等、任意时刻可重入，补跑遗漏终态回调；
- 迁移脚本 `v43_sql_change_module.sql`：单事务 + `IF NOT EXISTS` + 幂等权限种子 `ON CONFLICT DO NOTHING`。

### 14.2 安全与审计

- 所有状态迁移、校验快照、审批、预检、下发、manual 登记、结果回写、回滚联动均落 `sql_change_events` 或不可变表；
- 审批对象 `sql_text` / `sql_hash` / 人工 `rollback_sql` 创建后不可修改；
- 凭据明文禁入：只存 `credentials.name` 引用；`secrets` 仅存 Vault 路径/凭据名；计划/日志中不打印明文；
- 产物存 OSS 私有桶，经平台代理鉴权下载；`oss_client` 错误透传统一异常；
- SQL 传输不拼 shell；runner 侧 redact 机制覆盖 secrets；
- 审批禁止自批；权限码接入现有 RBAC；MCP 只读工具受 `sql_change:list` 约束；
- 平台不引入 LLM，不将 SQL/凭据发送外部模型。

### 14.3 自监控指标（S4 接入）

| 指标 | 目标/说明 |
|---|---|
| 预检硬失败率 / 各检查项失败分布 | 发现配置漂移（binlog FORMAT/ROW_IMAGE 等） |
| 自动回滚生成成功率 | 监控回滚产物可用性（目标 > 95%） |
| SQL 变更失败率与失败阶段 | 审批后失败 / 预检失败 / 执行失败分层 |
| 平均审批时长 / 执行时长 | 纳入 §11.4 统计 |
| 待审批积压量 / 超时未审批 | 管理看板告警 |
| 结果解析失败/缺片次数 | 告警并人工排查 |

---

## 15. 测试与质量要求

现有 BingOps 缺少自动化测试与 CI，本模块要求补齐（至少覆盖本模块核心逻辑）：

1. **静态校验单测**（pytest 表驱动）：DROP DATABASE/SCHEMA 拒绝、TRUNCATE 拒绝、非 DML/DDL 拒绝、多语句拒绝、UPDATE/DELETE 无 WHERE 含 `1=1`/`true` 恒真变体拒绝、scope=dml 拒 DDL / scope=ddl 拒 DML、CREATE TABLE/INDEX 与可逆 ALTER（ADD COLUMN/ADD INDEX/RENAME COLUMN）→ auto、DROP COLUMN/MODIFY COLUMN/DROP TABLE/RENAME TABLE → manual、DROP INDEX → auto、manual 缺 rollback_sql 422、SQL 大小超限 422、hash 规范化稳定性（注释/空白/关键字大小写不改变 hash，语义变化改变 hash）。
2. **风险分级单测**：manual → high；可逆 DDL / DML → medium；`auto_approve_risk_levels` 生效与默认全部需审批。
3. **状态机单测**：全部合法/非法迁移；终态不可逆；取消清空 pending 审批；manual strategy `approved → completed/failed`；回滚单完成联动原单 `rolled_back`（仅原单 `change_kind='change'` 且 `completed`）；失败终态不可重试；回滚单创建前置条件校验。
4. **审批单测**：或签权限校验（required_permission）、禁止自批（超管除外）、并发审批唯一 pending、重复决策拒绝、拒绝回退 rejected。
5. **预检与门禁单测**：`require_precheck` 开关；硬失败时 direct/ptosc/ghost 拒绝、manual 放行；大表判定拒绝 direct；同时仅一个预检运行；预检结果解析写入 request 摘要与 prechecks 历史。
6. **下发单测**：hash 重贴不一致 422；缺 SQL 422；目标缺失/目标不属于 DB 模型 422；凭据条目不存在/类型非 db_password/停用 422；PolarDB 拒绝 ptosc/ghost；PolarDB 自动拒绝 direct 以外的在线工具；策略枚举非法 422；活跃 execution 409；封禁窗口命中 409（经 job_service）；runbook 未启用/参数非法透传；`secrets` 只含凭据引用（无明文）。
7. **结果解析单测**：单行 ≤64KB、分段 64KB~2MB 拼接+hash 校验、缺片/hash 不符不写半成品并降级 manual、>2MB 转 manual、`result_parsed_at` 幂等、预检与主执行分流、回滚单联动原单 rolled_back、artifact 只由控制面写 OSS。
8. **迁移测试**：v43 幂等单事务；旧 SQL 工单回填映射（终态/取消/拒绝状态映射、hash 重算、`legacy_ticket_id` 唯一、重复执行不重复插入）；S1 后旧工单新建 SQL 被 422 引导；schema.sql 与 init_data.py 权限种子同步。
9. **API/集成测试**：PostgreSQL 事务回滚测试、统一响应信封、权限拒绝、detail 聚合结构、stats 口径、artifact 下载二进制流与 503、导出/下载鉴权。
10. **并发/可靠性测试**：并发审批、并发下发、重复 job-events 重放、对账任务重入；CI 执行 `pytest`、`ruff`、`mypy`；迁移在空库（`schema.sql`）与存量库（增量）各验证一次。

---

## 16. 实施分期

| 阶段 | 交付内容 | 说明 |
|---|---|---|
| **S0（已落地，旧形态）** | v39 工单插件 P1-a / P1-b：tickets 6 列、catalog 标记、sqlglot 校验器、dispatch hash 比对与 PolarDB 策略校验 | 保留为迁移窗口旧路径；S1 起停止新单 |
| **S1（v43 模块 MVP）** | 迁移 v43（建表 + 权限种子）+ `models/schemas/repositories/sql_change` + `validation/grading/state`（纯逻辑）+ request/approval/list/detail/validate/cancel/stats API + 飞书通知骨架；旧工单新建 SQL 阻断 + 回填脚本 + 前端列表/新建/详情/审批；单测 | 控制面不依赖 runner 即可上线：提单/审批/查询/统计可用 |
| **S2（预检与下发控制面）** | `sql_change_targets` + precheck API（创建只读 job）+ `dispatch`（job_service 下发 + secrets 透传 + hash 复核 + 策略/引擎校验）+ `manual-result` + `result_parser` 挂接 `event_consumer` + `artifact_service` + 回滚单流程 + reconciler + 前端下发/回滚/产物下载 | 依赖 job 系统已有能力；预检/执行真实链路待 S3 runner |
| **S3（runner P1-c）** | `sql-exec` 单入口脚本（内部 precheck/记录位点/执行/反解四阶段）+ `sql-precheck` 只读脚本 + 机器可读结果行与分段约定 + runner 镜像依赖 + 控制面拼接回写 OSS + runner 仓契约章节 | 依赖 §9.4 前提 1~5；先做只读预检 job 实测网络与 REPLICATION 权限的最小路径 |
| **S4（增强与收尾）** | runner 网关 TCP 隧道（§9.2）、pt-osc/gh-ost 工具载体落地、PolarDB binlog 兼容实测、PostgreSQL P2、日志 90 天 purge 清理任务、自监控指标、可选 MCP 只读工具、旧工单 SQL 列清理（v44）与兼容代码移除 | 旧工单迁移窗口关闭后执行清理 |

---

## 17. 风险与待确认项

| 风险/待确认 | 应对 |
|---|---|
| 旧 SQL 变更工单与新模块双轨期 | 明确切换窗口：S1 起停新单、活跃旧单窗口内按旧路径走完、终态旧单脚本回填；禁止双审批；窗口结束清理旧入口与列（§12.1） |
| 旧工单回填时字段缺失/不一致 | 回填以校验器重算 + 事件记录差异；缺 `rollback_kind` 的历史单按人工回滚处理；不回填活跃单避免状态漂移 |
| secrets 透传依赖凭据目录数据质量 | S2 前确认 `credentials` 已存在 `kind=db_password` 且绑定的 Vault 路径有效；下发前 422 指名条目问题；runbook 未声明 `DB_PASSWORD` 提前拦截 |
| 结果解析消费 job_step_logs 的性能与清理 | 仅在 execution 终态触发一次；分段上限 2MB；启用前补 `job_step_logs` 定期清理任务（当前 90 天 purge 未实现） |
| 跨 VPC DB:3306 不可达 / 跳板钥 local 不可达 | 属 S3 前置前提；不满足时退“只读预检实测 + 快照/人工回滚”路径；runner 隧道方案见 §9.2 |
| runner 镜像缺依赖与工具载体未定 | S3 开工前补齐镜像依赖清单；pt-osc/gh-ost 先定“目标机预装”或“镜像内置”并写入 runner 契约 |
| PolarDB 模型/vpc_id 采集缺失、binlog 兼容未实测 | 模型清单配置化并排查 CMDB 录入；`vpc_id` 缺失时走 `gateway_name` 兜底；binlog 反解先写版本矩阵验证用例，不通过退快照/人工 |
| 指标时序数据源缺失 | 本模块独立于监控系统：预检与结果回写基于 DB 只读查询与 runner 日志；不依赖 Prometheus |
| 旧工单/模块边界文档漂移 | 本文档为 SQL 变更唯一权威设计；`ticket-system.md` 旧 §18 已收敛为指向本文档的短章节；`change-management-design.md` 不再包含 SQL 变更设计 |
| 与现有无测试/手写迁移体系的摩擦 | 本模块强制补单测/集成测试；迁移脚本幂等单事务；后续推动 Alembic baseline（独立治理项） |
