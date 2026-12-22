-- ============================================================================
-- BingOps 运维平台数据库结构（全量基线）
-- 适用数据库：PostgreSQL 14+
-- 执行方式：psql -U <user> -d <dbname> -f sql/schema.sql
--
-- 基线状态：已整合 v2（CMDB 动态模型）、v3（同步任务）、v4（工单）、
--          v7（表驱动同步 / 结构对齐）迁移的最终结构，与 ORM 模型一致。
-- 存量库升级请走 sql/migrations/ 下的增量脚本，不要重跑本文件。
--
-- 说明：
-- - 旧版 v1 草稿表（hosts/host_groups/credentials/playbooks/deployments/
--   deployment_results/tasks/audit_logs）后端从未实现，已从基线移除；
--   相关权限码保留（前端动态菜单引用），待对应模块 v2 重新设计时复用。
-- - 发布/任务/工单等新模块表请按现行规范（BIGINT 主键 + JSONB + BaseMixin）
--   独立设计，勿复用已移除的 v1 草稿。
-- ============================================================================

-- ============================================================================
-- 认证与权限（Auth & RBAC）
-- ============================================================================

-- 用户表
CREATE TABLE users (
    id              BIGSERIAL PRIMARY KEY,
    username        VARCHAR(64)  NOT NULL UNIQUE,
    email           VARCHAR(255) NOT NULL UNIQUE,
    password_hash   VARCHAR(255),
    display_name    VARCHAR(128),
    auth_source     VARCHAR(16)  NOT NULL DEFAULT 'local',  -- 'local' | 'feishu'
    feishu_open_id  VARCHAR(128) UNIQUE,
    feishu_union_id VARCHAR(128),
    avatar_url      VARCHAR(512),
    is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
    is_superuser    BOOLEAN      NOT NULL DEFAULT FALSE,
    last_login_at   TIMESTAMPTZ,
    -- 登录限流：10 分钟窗口内失败 5 次锁定 1 小时（窗口/阈值/时长见 Settings）
    failed_login_count   INT          NOT NULL DEFAULT 0,
    last_failed_login_at TIMESTAMPTZ,
    locked_until         TIMESTAMPTZ,
    -- MFA（TOTP）：totp_secret 为 Fernet 加密后的密文，不得存明文
    totp_secret     VARCHAR(512),
    mfa_enabled     BOOLEAN      NOT NULL DEFAULT FALSE,
    mfa_bound_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_users_username ON users (username);
CREATE INDEX idx_users_email    ON users (email);

-- 角色表
CREATE TABLE roles (
    id          BIGSERIAL PRIMARY KEY,
    code        VARCHAR(64)  NOT NULL UNIQUE,
    name        VARCHAR(128) NOT NULL,
    description TEXT,
    is_system   BOOLEAN      NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 权限表
CREATE TABLE permissions (
    id          BIGSERIAL PRIMARY KEY,
    code        VARCHAR(128) NOT NULL UNIQUE,
    name        VARCHAR(128) NOT NULL,
    description TEXT,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 角色-权限关联表
CREATE TABLE role_permissions (
    role_id       BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    permission_id BIGINT NOT NULL REFERENCES permissions(id) ON DELETE CASCADE,
    PRIMARY KEY (role_id, permission_id)
);

-- 用户-角色关联表
CREATE TABLE user_roles (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role_id BIGINT NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, role_id)
);

-- ============================================================================
-- CMDB 配置管理数据库（v2 动态模型）
-- ============================================================================

-- 模型分类表
CREATE TABLE cmdb_model_categories (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(128) NOT NULL,               -- 显示名：计算资源、容器平台、网络...
    code        VARCHAR(64)  NOT NULL UNIQUE,         -- 编码：compute, container, network
    icon        VARCHAR(64),                          -- 图标标识
    sort_order  INT          NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 模型定义表
CREATE TABLE cmdb_models (
    id          BIGSERIAL PRIMARY KEY,
    category_id BIGINT       NOT NULL REFERENCES cmdb_model_categories(id),
    name        VARCHAR(128) NOT NULL,               -- 显示名：ECS 主机、K8s Pod
    code        VARCHAR(64)  NOT NULL UNIQUE,         -- 编码：aliyun_ecs, k8s_pod
    icon        VARCHAR(64),                          -- 图标标识
    description TEXT,
    is_builtin  BOOLEAN      NOT NULL DEFAULT FALSE,  -- 是否内置模型（不可删除）
    is_enabled  BOOLEAN      NOT NULL DEFAULT TRUE,   -- 是否启用
    layer       VARCHAR(32),                          -- 架构分层：access/service/middleware/storage/host/network/infra
    sort_order  INT          NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_cmdb_model_category ON cmdb_models (category_id);

-- 字段定义表
CREATE TABLE cmdb_model_fields (
    id              BIGSERIAL PRIMARY KEY,
    model_id        BIGINT       NOT NULL REFERENCES cmdb_models(id) ON DELETE CASCADE,
    name            VARCHAR(128) NOT NULL,             -- 显示名：CPU 核数、内网 IP
    code            VARCHAR(64)  NOT NULL,             -- 字段编码：cpu, private_ip
    field_type      VARCHAR(32)  NOT NULL,             -- string|number|boolean|date|datetime|enum|multi_enum|password|json
    group_name      VARCHAR(64),                      -- 字段分组：基础信息、网络配置、运维信息
    is_required     BOOLEAN      NOT NULL DEFAULT FALSE,
    is_unique       BOOLEAN      NOT NULL DEFAULT FALSE,
    is_searchable   BOOLEAN      NOT NULL DEFAULT TRUE,
    is_builtin      BOOLEAN      NOT NULL DEFAULT FALSE, -- 是否预置字段（不可删除）
    default_value   TEXT,
    placeholder     VARCHAR(256),
    options         JSONB,                            -- [{"label":"运行中","value":"running"},...]
    option_set_id   BIGINT,                           -- 引用公共选项库
    sort_order      INT          NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (model_id, code)
);

CREATE INDEX idx_cmdb_field_model ON cmdb_model_fields (model_id);

-- 模型关系定义表（关系简化方案：仅 belongs_to / relates_to 两类）
CREATE TABLE cmdb_model_relations (
    id                BIGSERIAL PRIMARY KEY,
    source_model_id   BIGINT       NOT NULL REFERENCES cmdb_models(id) ON DELETE CASCADE,
    target_model_id   BIGINT       NOT NULL REFERENCES cmdb_models(id) ON DELETE CASCADE,
    relation_type     VARCHAR(16)  NOT NULL,           -- 'belongs_to' | 'relates_to'
    relation_name     VARCHAR(128),                   -- 关系显示名：运行于、依赖于、关联
    description       TEXT,
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (source_model_id, target_model_id, relation_type)
);

-- 公共选项库
CREATE TABLE cmdb_option_sets (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(128) NOT NULL,                -- 显示名：资源状态、环境类型
    code        VARCHAR(64)  NOT NULL UNIQUE,          -- 编码：resource_status, env_type
    options     JSONB        NOT NULL,                -- [{"label":"运行中","value":"running","color":"green"},...]
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 资源实例表（动态模型，通用字段 + fields JSONB）
-- provider 语义（附录 B #19）：托管厂商，K8s 集群 ack→aliyun / gke→gcp / 自建→k8s
CREATE TABLE cmdb_resources (
    id                BIGSERIAL PRIMARY KEY,
    model_id          BIGINT       NOT NULL REFERENCES cmdb_models(id),
    name              VARCHAR(256) NOT NULL,
    provider          VARCHAR(32),                    -- 'aliyun' | 'aws' | 'gcp' | 'k8s' | 'manual'
    provider_id       VARCHAR(256),                   -- 云厂商原始 ID（K8s: cluster/ns/name）
    cloud_account     VARCHAR(128),                   -- 云账号 ID（K8s: cluster_id）
    region            VARCHAR(64),
    zone              VARCHAR(64),
    status            VARCHAR(32)  DEFAULT 'unknown', -- running|stopped|maintenance|unknown；NULL = 资源类型无生命周期状态
    fields            JSONB        NOT NULL DEFAULT '{}', -- 动态字段（按模型定义过滤后落库）
    resource_version  VARCHAR(64),                    -- 幂等版本号（K8s resourceVersion）
    synced_at         TIMESTAMPTZ,
    source            VARCHAR(32)  NOT NULL DEFAULT 'manual',  -- 'manual' | 'discovery'
    deleted_at        TIMESTAMPTZ,                    -- 软删除
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (model_id, provider, provider_id, cloud_account)
);

CREATE INDEX idx_cmdb_resource_model     ON cmdb_resources (model_id);
CREATE INDEX idx_cmdb_resource_provider  ON cmdb_resources (provider);
CREATE INDEX idx_cmdb_resource_status    ON cmdb_resources (status);
CREATE INDEX idx_cmdb_resource_name      ON cmdb_resources (name);
CREATE INDEX idx_cmdb_resource_region    ON cmdb_resources (region);
CREATE INDEX idx_cmdb_resource_account   ON cmdb_resources (cloud_account);
CREATE INDEX idx_cmdb_resource_synced    ON cmdb_resources (synced_at);
CREATE INDEX idx_cmdb_resource_fields    ON cmdb_resources USING GIN (fields);

-- 业务域（业务域 → 应用 → 资源 三层归属的业务分组层；前置：cmdb_business_apps.business_id 外键引用）
CREATE TABLE cmdb_business_domains (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(128) NOT NULL,
    code        VARCHAR(64)  NOT NULL UNIQUE,
    owner       VARCHAR(128),
    description TEXT,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 业务应用表
CREATE TABLE cmdb_business_apps (
    id          BIGSERIAL PRIMARY KEY,
    app_code    VARCHAR(64)  NOT NULL UNIQUE,
    name        VARCHAR(256) NOT NULL,
    description TEXT,
    team        VARCHAR(128),
    owner       VARCHAR(128),
    department  VARCHAR(128),
    labels      JSONB        NOT NULL DEFAULT '{}',
    repo_url    VARCHAR(512),                          -- 代码仓库地址（研发资产坐标）
    pipelines   JSONB        NOT NULL DEFAULT '{}',    -- {环境: 流水线地址}，key 对齐 env 标签值域
    business_id BIGINT       REFERENCES cmdb_business_domains(id), -- 归属业务域（可空，渐进补挂）
    dependencies JSONB       NOT NULL DEFAULT '[]',    -- 依赖声明：[internal app_code / external url]
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_cmdb_app_team  ON cmdb_business_apps (team);
CREATE INDEX idx_cmdb_app_owner ON cmdb_business_apps (owner);

-- 应用-资源显式关联表（#13 物化：tag 自动归集 + manual 手动绑定）
CREATE TABLE cmdb_app_resources (
    id          BIGSERIAL PRIMARY KEY,
    app_id      BIGINT       NOT NULL REFERENCES cmdb_business_apps(id) ON DELETE CASCADE,
    resource_id BIGINT       NOT NULL REFERENCES cmdb_resources(id) ON DELETE CASCADE,
    source      VARCHAR(16)  NOT NULL DEFAULT 'tag',
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (app_id, resource_id)
);

CREATE INDEX idx_cmdb_app_resource_resource ON cmdb_app_resources (resource_id);

-- 资源收藏（我的关注：用户级个人视图标记）
CREATE TABLE cmdb_resource_favorites (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT       NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    resource_id BIGINT       NOT NULL REFERENCES cmdb_resources(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, resource_id)
);

CREATE INDEX idx_cmdb_fav_user ON cmdb_resource_favorites (user_id);

-- 从属关系表（层级归属，树形结构）
CREATE TABLE cmdb_belongs_to (
    id              BIGSERIAL PRIMARY KEY,
    child_id        BIGINT       NOT NULL REFERENCES cmdb_resources(id) ON DELETE CASCADE,
    parent_id       BIGINT       NOT NULL REFERENCES cmdb_resources(id) ON DELETE CASCADE,
    description     VARCHAR(256),
    synced_at       TIMESTAMPTZ,
    source          VARCHAR(32)  NOT NULL DEFAULT 'discovery',
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (child_id, parent_id)
);

CREATE INDEX idx_cmdb_belongs_child  ON cmdb_belongs_to (child_id);
CREATE INDEX idx_cmdb_belongs_parent ON cmdb_belongs_to (parent_id);

-- 关联关系表（对等关联，图结构）
CREATE TABLE cmdb_relates_to (
    id              BIGSERIAL PRIMARY KEY,
    source_id       BIGINT       NOT NULL REFERENCES cmdb_resources(id) ON DELETE CASCADE,
    target_id       BIGINT       NOT NULL REFERENCES cmdb_resources(id) ON DELETE CASCADE,
    description     VARCHAR(256),
    kind            VARCHAR(32)  NOT NULL DEFAULT '',
    attributes      JSONB        NOT NULL DEFAULT '{}',
    synced_at       TIMESTAMPTZ,
    source          VARCHAR(32)  NOT NULL DEFAULT 'discovery',
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (source_id, target_id, kind)
);

CREATE INDEX idx_cmdb_relates_source ON cmdb_relates_to (source_id);
CREATE INDEX idx_cmdb_relates_target ON cmdb_relates_to (target_id);

-- 标签定义表
CREATE TABLE cmdb_tag_definitions (
    id              BIGSERIAL PRIMARY KEY,
    tag_key         VARCHAR(128) NOT NULL UNIQUE,
    name            VARCHAR(256) NOT NULL,
    description     TEXT,
    category        VARCHAR(32)  NOT NULL DEFAULT 'custom',
    value_type      VARCHAR(16)  NOT NULL DEFAULT 'string',
    allowed_values  JSONB,
    editable        BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 资源标签关联表（无资源外键以外的审计约束；source: manual 手动优先，cloud 云侧可覆盖）
CREATE TABLE cmdb_resource_tags (
    id              BIGSERIAL PRIMARY KEY,
    resource_id     BIGINT       NOT NULL REFERENCES cmdb_resources(id) ON DELETE CASCADE,
    tag_key         VARCHAR(128) NOT NULL,
    tag_value       TEXT         NOT NULL,
    source          VARCHAR(16)  NOT NULL DEFAULT 'manual',
    raw_key         VARCHAR(256),
    synced_at       TIMESTAMPTZ,
    operator        VARCHAR(128),
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (resource_id, tag_key, source)
);

CREATE INDEX idx_cmdb_tag_resource  ON cmdb_resource_tags (resource_id);
CREATE INDEX idx_cmdb_tag_key       ON cmdb_resource_tags (tag_key);
CREATE INDEX idx_cmdb_tag_value     ON cmdb_resource_tags (tag_value);
CREATE INDEX idx_cmdb_tag_key_value ON cmdb_resource_tags (tag_key, tag_value);
CREATE INDEX idx_cmdb_tag_source    ON cmdb_resource_tags (source);

-- 同步任务配置表（同步与否的唯一事实源：未配置或禁用 → 消费端直接跳过）
-- 同一 (task_type, target_id) 允许多个任务：按资源类型拆分独立调度（v8 放开唯一约束）
CREATE TABLE cmdb_sync_tasks (
    id              BIGSERIAL PRIMARY KEY,
    name            VARCHAR(256) NOT NULL,               -- 任务名称（显示用）
    task_type       VARCHAR(16)  NOT NULL,               -- 'k8s' | 'cloud'
    provider        VARCHAR(32),                         -- 云厂商: aliyun|aws|gcp（cloud 类型必填）
    target_id       VARCHAR(256) NOT NULL,               -- 目标标识: 集群ID 或 云账号ID
    resource_types  JSONB        NOT NULL DEFAULT '[]',  -- 资源类型白名单（空 = 全部类型）
    schedule        VARCHAR(64),                         -- cron 表达式（cloud 类型使用）
    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,  -- 是否启用
    description     TEXT,
    last_synced_at  TIMESTAMPTZ,                         -- 最近一次同步时间
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_cmdb_sync_task_type    ON cmdb_sync_tasks (task_type);
CREATE INDEX idx_cmdb_sync_task_enabled ON cmdb_sync_tasks (enabled);
CREATE INDEX idx_cmdb_sync_task_target  ON cmdb_sync_tasks (target_id);

-- 变更记录表（审计需活过资源删除，故 resource_id 无外键）
CREATE TABLE cmdb_change_logs (
    id              BIGSERIAL PRIMARY KEY,
    resource_id     BIGINT       NOT NULL,
    model_id        BIGINT,                          -- 冗余模型 ID
    change_type     VARCHAR(16)  NOT NULL,           -- create | update | delete
    field           VARCHAR(128),
    old_value       TEXT,
    new_value       TEXT,
    source          VARCHAR(32)  NOT NULL DEFAULT 'manual',
    operator        VARCHAR(128),
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_cmdb_change_resource ON cmdb_change_logs (resource_id);
CREATE INDEX idx_cmdb_change_model    ON cmdb_change_logs (model_id);
CREATE INDEX idx_cmdb_change_type     ON cmdb_change_logs (change_type);
CREATE INDEX idx_cmdb_change_time     ON cmdb_change_logs (created_at);

-- ============================================================================
-- 凭据目录（平台级：只存 Vault 引用与元数据，明文禁入）
-- 主机标签 ssh_credential = credentials.name；任务不再携带 SSH 凭据
-- 设计见 docs/task-system-design.md §5
-- ============================================================================

CREATE TABLE credentials (
    id               BIGSERIAL PRIMARY KEY,
    name             VARCHAR(128) NOT NULL UNIQUE,      -- 引用键（全局唯一：标签里是裸字符串）
    kind             VARCHAR(32)  NOT NULL,             -- ssh_key|cloud_ak|db_password|api_token|kubeconfig
    -- v33 已删除 login_user：跨用户是常态（同一把钥匙授权给不同主机的不同用户），
    -- 登录身份属于主机（标签 ssh_user），不属于钥匙材料
    vault_path       VARCHAR(512) NOT NULL,             -- 只存路径，绝不存值
    vault_field      VARCHAR(128),                      -- KV 字段名（入口收 path#field 单串，存储拆两列）
    -- v36 删除 cloud_account / region / is_default：它们只服务于已废弃的
    -- “按机器自动解析凭据”链路（v34 改为执行时人选），无消费方即噪声
    verify_state     VARCHAR(16)  NOT NULL DEFAULT 'unknown',  -- runner 回填：unknown|ok|failed
    last_verified_at TIMESTAMPTZ,
    remark           TEXT,
    is_active        BOOLEAN      NOT NULL DEFAULT TRUE,
    created_by       BIGINT       REFERENCES users(id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- v36 已删除 uq_credential_default_per_kind（默认凭据概念随 is_default 一起消失）
CREATE INDEX idx_credential_kind ON credentials (kind);

-- ============================================================================
-- 中转网关（bastion）：网络拓扑事实，不是任务属性
-- 选路由机器所属 VPC 在执行期算出（v35 单一维度），见 §5.2
-- ============================================================================

CREATE TABLE job_gateways (
    id               BIGSERIAL PRIMARY KEY,
    name             VARCHAR(128) NOT NULL UNIQUE,
    host             VARCHAR(128) NOT NULL,
    port             INT          NOT NULL DEFAULT 22,
    login_user       VARCHAR(64)  NOT NULL DEFAULT 'root',
    -- 网关自身登录钥匙：引用 credentials.name（可反查“哪些网关还在用这把钥匙”）
    ssh_credential   VARCHAR(128),
    -- 本网关接管哪些 VPC（与 cmdb_resources.fields->>'vpc_id' 比对）
    -- 空数组 = 不接管任何机器（不提供全局兜底，避免误配接管全部流量）；
    -- 同一 VPC 只允许被一条启用网关声明（服务层写入校验）
    vpc_ids        JSONB        NOT NULL DEFAULT '[]',
    remark           TEXT,
    is_active        BOOLEAN      NOT NULL DEFAULT TRUE,
    created_by       BIGINT       REFERENCES users(id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_job_gateway_active ON job_gateways (is_active);

-- ============================================================================
-- 任务系统 runbook 定义（前置于工单系统：tickets.runbook_id 与
-- job_executions.runbook_id 外键依赖 runbooks，初始化顺序必须先建）
-- ============================================================================

CREATE TABLE runbooks (
    id            BIGSERIAL PRIMARY KEY,
    name          VARCHAR(128) NOT NULL UNIQUE,
    category      VARCHAR(64),
    description   TEXT,
    params_schema JSONB        NOT NULL DEFAULT '{}',
    -- 凭据三层分离（v27）：需走 Vault 的入参声明 {变量名: {required, description, default_ref}}
    secrets_schema JSONB       NOT NULL DEFAULT '{}',
    -- 唯一步骤（v29 扁平化：一个 runbook = 一个步骤，steps 数组列已删除）
    exec_type        VARCHAR(16)  NOT NULL DEFAULT 'ansible',  -- ansible|shell|python|terraform
    entry            TEXT         NOT NULL DEFAULT '',         -- playbook/脚本路径、tf 目录；shell 为命令字符串
    run_on           VARCHAR(16)  NOT NULL DEFAULT 'target',   -- target=SSH 目标机 | local=runner 本机
    timeout_sec      INT          NOT NULL DEFAULT 600,
    -- v30 已删除 undo_command / serial / batch_pause_sec（并发度下沉为执行机部署级配置）
    -- v37 已删除 rollbackable：平台不提供回滚，失败由人看日志修
    connection    JSONB        NOT NULL DEFAULT '{}',   -- {ssh_user, ssh_key_ref, become, become_method, become_user}
    target_models JSONB        NOT NULL DEFAULT '["aliyun_ecs", "gcp_compute"]',
    -- v36 已删除 default_target_resource_ids / default_code_ref：目标机与代码
    -- 版本属于每次执行，缓存在模板上会把“必须确认的一步”变成预选项
    version       INT          NOT NULL DEFAULT 1,
    risk_level    VARCHAR(16)  NOT NULL DEFAULT 'low',
    is_active     BOOLEAN      NOT NULL DEFAULT TRUE,
    created_by    BIGINT       REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 工单处理组（派单/值班的最小单位，与 RBAC 角色解耦；前置：
-- ticket_catalog.default_group_id 与 tickets.group_id 外键依赖）
CREATE TABLE ticket_groups (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(128) NOT NULL UNIQUE,
    description TEXT,
    members     JSONB        NOT NULL DEFAULT '[]',   -- 用户 ID 数组
    is_active   BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 两级服务目录（parent_id=NULL 为一级分类；事项挂难度/默认风险/默认类型/默认处理组；
-- 前置：tickets.catalog_item_id 外键依赖）
CREATE TABLE ticket_catalog (
    id                 BIGSERIAL PRIMARY KEY,
    name               VARCHAR(128) NOT NULL UNIQUE,
    parent_id          BIGINT       REFERENCES ticket_catalog(id) ON DELETE CASCADE,
    description        TEXT,
    difficulty         VARCHAR(16)  NOT NULL DEFAULT 'simple',  -- simple|medium|hard
    default_risk       VARCHAR(16)  NOT NULL DEFAULT 'low',     -- low|medium|high
    default_type       VARCHAR(32)  NOT NULL DEFAULT 'request', -- 语义 ticket_type
    default_group_id   BIGINT       REFERENCES ticket_groups(id), -- 默认处理组（路由配置化）
    requires_sql       BOOLEAN      NOT NULL DEFAULT FALSE,     -- 该事项是否必须填变更 SQL
    sql_scope          VARCHAR(8)   NOT NULL DEFAULT 'both',    -- dml|ddl|both
    is_active          BOOLEAN      NOT NULL DEFAULT TRUE,
    sort_order         INT          NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_ticket_catalog_parent ON ticket_catalog (parent_id);

-- ============================================================================
-- 工单系统
-- ============================================================================

-- 工单主表
CREATE TABLE tickets (
    id                  BIGSERIAL PRIMARY KEY,
    ticket_no           VARCHAR(32)  NOT NULL UNIQUE,        -- 工单号（TK{id:08d}）
    title               VARCHAR(256) NOT NULL,
    description         TEXT,
    ticket_type         VARCHAR(32)  NOT NULL DEFAULT 'general',  -- general|request|change|incident
    status              VARCHAR(16)  NOT NULL DEFAULT 'open',     -- open|in_progress|resolved|closed|cancelled
    priority            VARCHAR(16)  NOT NULL DEFAULT 'medium',   -- low|medium|high|urgent
    creator_id          BIGINT       NOT NULL REFERENCES users(id),
    assignee_id         BIGINT       REFERENCES users(id),
    related_resource_id BIGINT       REFERENCES cmdb_resources(id) ON DELETE SET NULL,
    runbook_id          BIGINT       REFERENCES runbooks(id),   -- 下发时处理人选定的 runbook（执行工具）
    job_params          JSONB        NOT NULL DEFAULT '{}',
    code_ref            VARCHAR(128),                            -- git tag 快照（同 job_executions）
    approval_status     VARCHAR(16),                             -- none|pending|approved|rejected
    risk_level          VARCHAR(16)  NOT NULL DEFAULT 'low',     -- 事项 default_risk 快照，驱动审批门控
    catalog_item_id     BIGINT       REFERENCES ticket_catalog(id), -- 服务目录事项（二级）
    group_id            BIGINT       REFERENCES ticket_groups(id),  -- 处理组路由
    difficulty          VARCHAR(16),                             -- 建单时从目录快照 simple|medium|hard
    started_at          TIMESTAMPTZ,                             -- 开始处理时间（响应时长计算）
    target_resource_ids JSONB        NOT NULL DEFAULT '[]',      -- 执行目标资源 ID 列表（运维下发时填写，多选唯一入口）
    business_app_id     BIGINT       REFERENCES cmdb_business_apps(id), -- 关联业务应用（上下文；申请类开通归属）
    change_sql          TEXT,                                  -- SQL 变更：变更 SQL（审批对象）
    sql_hash            VARCHAR(64),                           -- sha256(规范化 SQL)，审批↔执行锚点
    rollback_sql        TEXT,                                  -- 回滚 SQL（自动生成或人工填写）
    rollback_kind       VARCHAR(16),                           -- auto|manual|none
    ddl_strategy        VARCHAR(16)  NOT NULL DEFAULT 'direct', -- direct|ptosc|ghost|manual
    snapshot_ref        VARCHAR(512),                          -- 执行前快照引用（OSS key / job_step）
    resolved_at         TIMESTAMPTZ,
    closed_at           TIMESTAMPTZ,
    created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ticket_status     ON tickets (status);
CREATE INDEX idx_ticket_type       ON tickets (ticket_type);
CREATE INDEX idx_ticket_priority   ON tickets (priority);
CREATE INDEX idx_ticket_creator    ON tickets (creator_id);
CREATE INDEX idx_ticket_assignee   ON tickets (assignee_id);
CREATE INDEX idx_ticket_created_at ON tickets (created_at DESC);

-- 工单流转/评论记录表（不可变，仅 created_at）
CREATE TABLE ticket_comments (
    id          BIGSERIAL PRIMARY KEY,
    ticket_id   BIGINT      NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    user_id     BIGINT      NOT NULL REFERENCES users(id),
    action      VARCHAR(16) NOT NULL,              -- create|comment|assign|status_change
    content     TEXT,
    from_value  VARCHAR(64),                       -- assign/status_change 的原值
    to_value    VARCHAR(64),                       -- assign/status_change 的新值
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ticket_comment_ticket ON ticket_comments (ticket_id);
CREATE INDEX idx_ticket_comment_time   ON ticket_comments (created_at);

-- 工单附件表（不可变，仅 created_at；对象实体存 OSS 私有桶，本表只存元数据）
CREATE TABLE ticket_attachments (
    id           BIGSERIAL PRIMARY KEY,
    ticket_id    BIGINT       NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    filename     VARCHAR(256) NOT NULL,
    size         BIGINT       NOT NULL,
    content_type VARCHAR(128),
    oss_key      VARCHAR(512) NOT NULL,             -- {prefix}/{ticket_id}/{uuid}/{filename}
    uploaded_by  BIGINT       NOT NULL REFERENCES users(id),
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ticket_attachment_ticket ON ticket_attachments (ticket_id);
CREATE INDEX idx_ticket_attachment_time   ON ticket_attachments (created_at);

-- 工单审批记录表（不可变，仅 created_at；P3 审批挂接）
CREATE TABLE ticket_approvals (
    id          BIGSERIAL PRIMARY KEY,
    ticket_id   BIGINT      NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    approver_id BIGINT      NOT NULL REFERENCES users(id),
    action      VARCHAR(16) NOT NULL,              -- approve|reject
    comment     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_ticket_approval_ticket ON ticket_approvals (ticket_id);

-- 变更封禁窗口（scope=NULL 表示全局；JSONB 数组限定 model_code）
CREATE TABLE change_freezes (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(128) NOT NULL,
    reason      TEXT,
    scope       JSONB,
    starts_at   TIMESTAMPTZ  NOT NULL,
    ends_at     TIMESTAMPTZ  NOT NULL,
    created_by  BIGINT       REFERENCES users(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CHECK (ends_at > starts_at)
);

CREATE INDEX idx_change_freeze_time ON change_freezes (starts_at, ends_at);

-- 运维值班表（日期 × 组 × 三线支持；tier1 自动派单来源，tier3 变更审批来源）
CREATE TABLE oncall_schedules (
    id          BIGSERIAL PRIMARY KEY,
    group_id    BIGINT      NOT NULL REFERENCES ticket_groups(id) ON DELETE CASCADE,
    oncall_date DATE        NOT NULL,
    tier1       JSONB       NOT NULL DEFAULT '[]',
    tier2       JSONB       NOT NULL DEFAULT '[]',
    tier3       JSONB       NOT NULL DEFAULT '[]',
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (group_id, oncall_date)
);
CREATE INDEX idx_oncall_date ON oncall_schedules (oncall_date);

-- ============================================================================
-- 任务系统 job 执行明细
-- ============================================================================

CREATE TABLE job_executions (
    id               BIGSERIAL PRIMARY KEY,
    runbook_id       BIGINT       NOT NULL REFERENCES runbooks(id),
    runbook_version  INT          NOT NULL,
    code_ref         VARCHAR(128) NOT NULL,
    params           JSONB        NOT NULL DEFAULT '{}',
    -- 执行期密钥引用快照 {变量名: Vault 钥匙名}（v27）；只存钥匙名，明文永不入库
    secrets          JSONB        NOT NULL DEFAULT '{}',
    target_resources JSONB        NOT NULL DEFAULT '[]',
    -- 创建时快照的唯一步骤对象（v29：与 runbooks 步骤列同构）
    step_snapshot    JSONB        NOT NULL DEFAULT '{}',
    connection       JSONB        NOT NULL DEFAULT '{}',
    status           VARCHAR(32)  NOT NULL DEFAULT 'pending',  -- pending|running|success|failed|cancelled
    -- v37 已删除 rollback_policy（manual|auto）：无回滚则无策略之分
    ticket_id        BIGINT,
    triggered_by     BIGINT       NOT NULL REFERENCES users(id),
    started_at       TIMESTAMPTZ,
    finished_at      TIMESTAMPTZ,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_job_exec_status  ON job_executions (status);
CREATE INDEX idx_job_exec_runbook ON job_executions (runbook_id);

CREATE TABLE job_steps (
    id            BIGSERIAL PRIMARY KEY,
    execution_id  BIGINT      NOT NULL REFERENCES job_executions(id) ON DELETE CASCADE,
    step_key      VARCHAR(64) NOT NULL,
    step_name     VARCHAR(128),
    type          VARCHAR(16) NOT NULL DEFAULT 'ansible',
    -- v37 已删除 attempt_type（do|rollback）：一步一行，不存在第二次尝试
    status        VARCHAR(32) NOT NULL DEFAULT 'pending',
    serial        VARCHAR(16),
    exit_code     INT,
    error_message TEXT,
    started_at    TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_job_step_key UNIQUE (execution_id, step_key)
);
CREATE INDEX idx_job_step_exec ON job_steps (execution_id);

CREATE TABLE job_step_logs (
    id        BIGSERIAL PRIMARY KEY,
    step_id   BIGINT      NOT NULL REFERENCES job_steps(id) ON DELETE CASCADE,
    seq       INT         NOT NULL,
    level     VARCHAR(16) NOT NULL DEFAULT 'info',
    host      VARCHAR(128),
    line      TEXT        NOT NULL,
    logged_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_job_step_log_seq UNIQUE (step_id, seq)
);
CREATE INDEX idx_job_log_step ON job_step_logs (step_id, seq);

-- ============================================================================
-- 监控告警事件闭环层（设计见 docs/monitoring-design.md）
-- ============================================================================

CREATE TABLE monitoring_sources (
    id            BIGSERIAL PRIMARY KEY,
    name          VARCHAR(64)  NOT NULL UNIQUE,   -- 数据源名称（executor 连接标识）
    type          VARCHAR(16)  NOT NULL,          -- clickhouse | victoria | prometheus
    host          VARCHAR(255) NOT NULL,
    port          INT          NOT NULL,
    database_name VARCHAR(64),                    -- CH database；VM/prometheus 留空
    username      VARCHAR(64),                    -- 只读账号（红线：禁 default/写权限）
    password_ref  VARCHAR(128) NOT NULL,          -- 凭据引用名（凭据在 executor 侧 env）
    secure        BOOLEAN      NOT NULL DEFAULT FALSE,  -- TLS
    enabled       BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE notify_channels (
    id         BIGSERIAL PRIMARY KEY,
    name       VARCHAR(64)  NOT NULL UNIQUE,   -- 渠道名称（如 feishu-prod-group）
    type       VARCHAR(16)  NOT NULL,          -- feishu_webhook（预留 dingtalk|wecom 扩展）
    secret_ref VARCHAR(128) NOT NULL,          -- webhook URL 凭据引用名（URL 含 secret）
    extra      JSONB NOT NULL DEFAULT '{}',    -- 非敏感参数（@手机号列表等）
    enabled    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE alert_events (
    id             BIGSERIAL PRIMARY KEY,
    source         VARCHAR(32)  NOT NULL,
    rule_code      VARCHAR(128) NOT NULL,
    rule_name      VARCHAR(255),
    status         VARCHAR(16)  NOT NULL DEFAULT 'firing',  -- firing|resolved|error|recorded(日志事件流水)
    window_start   TIMESTAMPTZ,
    window_end     TIMESTAMPTZ,
    first_seen_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    last_seen_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    resolved_at    TIMESTAMPTZ,
    resolve_reason VARCHAR(32),                             -- resolved_event | stale_timeout
    total_count    BIGINT       NOT NULL DEFAULT 0,
    severity       SMALLINT     NOT NULL DEFAULT 2,         -- 对齐夜莺：1严重 2中等 3轻微
    labels         JSONB        NOT NULL DEFAULT '{}',
    resource_ids   JSONB        NOT NULL DEFAULT '[]',      -- CMDB 尽力匹配
    details        JSONB,                                   -- 来源明细黑盒
    error          TEXT,
    monitoring_source_id BIGINT,   -- 事件的数据源归属（规则绑定源；直报为 NULL）
    rule_kind      VARCHAR(8),     -- 告警类型：log(事件型) | metric(状态型)，写入时定型
    claimed_by     BIGINT,         -- 认领人 users.id（v29）
    claimed_at     TIMESTAMPTZ,    -- 认领时间（MTTA 起点）
    verdict        VARCHAR(16),    -- 处置结论：valid | false_positive | duplicate
    ticket_id      BIGINT,                                  -- 逻辑引用 tickets.id
    group_id       BIGINT,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 活跃 firing 唯一：同源同规则同数据源只有一条进行中事件（幂等合并的数据库保证）
CREATE UNIQUE INDEX uq_alert_active_firing
    ON alert_events (source, rule_code, COALESCE(monitoring_source_id, 0)) WHERE status = 'firing';
CREATE INDEX idx_alert_events_status_time ON alert_events (status, first_seen_at);
CREATE INDEX idx_alert_events_last_seen ON alert_events (last_seen_at) WHERE status = 'firing';
CREATE INDEX idx_alert_events_labels ON alert_events USING gin (labels);
CREATE INDEX idx_alert_events_kind_time ON alert_events (rule_kind, first_seen_at);

CREATE TABLE alert_rules (
    id               BIGSERIAL PRIMARY KEY,
    source           VARCHAR(32)  NOT NULL,
    code             VARCHAR(128) NOT NULL,   -- 对齐执行器 rule_code
    name             VARCHAR(255),
    group_id         BIGINT,                  -- 开单处理组（ticket_groups.id）
    stale_minutes    INT          NOT NULL DEFAULT 5,   -- 建议 2~3 × 执行器评估间隔
    default_severity SMALLINT     NOT NULL DEFAULT 2,   -- payload 未带 severity 时取值
    static_labels    JSONB        NOT NULL DEFAULT '{}', -- 平台侧补齐 labels
    notify_enabled   BOOLEAN      NOT NULL DEFAULT TRUE, -- false = 只记录不开单
    enabled          BOOLEAN      NOT NULL DEFAULT TRUE,
    -- 二期：评估契约字段（分发源）
    source_id             BIGINT REFERENCES monitoring_sources(id),
    eval_sql              TEXT,      -- 契约：单行两列 error_count + log_details
    threshold             BIGINT     NOT NULL DEFAULT 1,
    interval_minutes      INT        NOT NULL DEFAULT 1,
    eval_interval_seconds INT        NOT NULL DEFAULT 60,  -- 规则级扫描间隔（秒），与查询窗口独立
    repeat_notify_minutes INT        NOT NULL DEFAULT 1,   -- 指标告警重复提醒间隔（分钟）
    for_rounds            INT        NOT NULL DEFAULT 1,  -- 连续 M 轮达标才报 firing
    detail_limit          INT        NOT NULL DEFAULT 10,
    grafana_url           TEXT,
    feishu_card_template  JSONB,
    notify_channel_id     BIGINT REFERENCES notify_channels(id),
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_alert_rules_source_code UNIQUE (source, code)
);

CREATE TABLE alert_mutes (
    id         BIGSERIAL PRIMARY KEY,
    name       VARCHAR(64)  NOT NULL UNIQUE,   -- 屏蔽规则名称（suppress_reason 引用）
    rule_code  VARCHAR(128),                   -- NULL = 全部规则；非空 = 精确匹配
    labels     JSONB NOT NULL DEFAULT '{}',    -- 匹配器：事件 labels 须包含全部键值对；{} = 不过滤
    starts_at  TIMESTAMPTZ NOT NULL,
    ends_at    TIMESTAMPTZ NOT NULL,
    note       TEXT,                           -- 屏蔽原因（变更单号/操作人说明等）
    enabled    BOOLEAN NOT NULL DEFAULT TRUE,
    created_by BIGINT,                         -- 创建人 users.id（逻辑引用）
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- 变更管理模块（docs/change-management-design.md，v41）
-- ============================================================================

CREATE TABLE change_requests (
    id                      BIGSERIAL PRIMARY KEY,
    change_no               VARCHAR(32)  NOT NULL UNIQUE,
    title                   VARCHAR(256) NOT NULL,
    description             TEXT,
    source                  VARCHAR(16)  NOT NULL DEFAULT 'api',
    declared_type           VARCHAR(16)  NOT NULL DEFAULT 'normal',
    determined_type         VARCHAR(16)  NOT NULL DEFAULT 'normal',
    fix_kind                VARCHAR(16)  NOT NULL DEFAULT 'other',
    emergency_justification TEXT,
    risk_level              VARCHAR(16)  NOT NULL DEFAULT 'low',
    creator_id              BIGINT       NOT NULL REFERENCES users(id),
    rollback_cmd            TEXT,
    primary_business_app_id BIGINT,
    code_ref                VARCHAR(128) NOT NULL DEFAULT '',
    previous_code_ref       VARCHAR(128) NOT NULL DEFAULT '',
    external_url            VARCHAR(512) NOT NULL DEFAULT '',
    repo_url                VARCHAR(512),
    gray_scale              JSONB        NOT NULL DEFAULT '[]',
    observe_secs            INT          NOT NULL DEFAULT 0,
    high_priority           BOOLEAN      NOT NULL DEFAULT FALSE,
    status                  VARCHAR(32)  NOT NULL DEFAULT 'created',
    status_reason           TEXT,
    requires_approval       BOOLEAN      NOT NULL DEFAULT FALSE,
    grading_snapshot        JSONB        NOT NULL DEFAULT '{}',
    approved_at             TIMESTAMPTZ,
    frozen_at               TIMESTAMPTZ,
    created_at              TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_change_request_status     ON change_requests (status);
CREATE INDEX idx_change_request_creator    ON change_requests (creator_id);
CREATE INDEX idx_change_request_created_at ON change_requests (created_at DESC);
CREATE INDEX idx_change_request_determined ON change_requests (determined_type);

CREATE TABLE change_files (
    id         BIGSERIAL PRIMARY KEY,
    change_id  BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    file_path  TEXT        NOT NULL,
    file_kind  VARCHAR(16) NOT NULL,
    additions  INT         NOT NULL DEFAULT 0 CHECK (additions >= 0),
    deletions  INT         NOT NULL DEFAULT 0 CHECK (deletions >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_change_file_change ON change_files (change_id);

CREATE TABLE change_impact_targets (
    id           BIGSERIAL PRIMARY KEY,
    change_id    BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    target_type  VARCHAR(16) NOT NULL,
    target_id    BIGINT      NOT NULL,
    source       VARCHAR(16) NOT NULL,
    status       VARCHAR(16) NOT NULL DEFAULT 'suggested',
    confidence   VARCHAR(8),
    evidence     JSONB       NOT NULL DEFAULT '{}',
    confirmed_by BIGINT      REFERENCES users(id) ON DELETE SET NULL,
    confirmed_at TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_change_impact_target UNIQUE (change_id, target_type, target_id)
);
CREATE INDEX idx_change_impact_change_status ON change_impact_targets (change_id, status);
CREATE INDEX idx_change_impact_target        ON change_impact_targets (target_type, target_id);

CREATE TABLE verification_stages (
    id          BIGSERIAL PRIMARY KEY,
    change_id   BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    stage       VARCHAR(32) NOT NULL,
    status      VARCHAR(16) NOT NULL DEFAULT 'pending',
    required    BOOLEAN     NOT NULL DEFAULT TRUE,
    report_url  TEXT,
    summary     TEXT,
    started_at  TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_verification_stage UNIQUE (change_id, stage)
);
CREATE INDEX idx_verification_stage_change ON verification_stages (change_id);

CREATE TABLE change_gate_decisions (
    id               BIGSERIAL PRIMARY KEY,
    change_id        BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    decision_type    VARCHAR(32) NOT NULL,
    approved         BOOLEAN     NOT NULL,
    reason           TEXT,
    gray_scale       JSONB       NOT NULL DEFAULT '[]',
    observe_secs     INT         NOT NULL DEFAULT 0,
    require_approval BOOLEAN     NOT NULL DEFAULT FALSE,
    budget_snapshot  JSONB       NOT NULL DEFAULT '{}',
    rules_triggered  JSONB       NOT NULL DEFAULT '[]',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_change_gate_change_time ON change_gate_decisions (change_id, created_at DESC);

CREATE TABLE change_approvals (
    id                  BIGSERIAL PRIMARY KEY,
    change_id           BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    approval_type       VARCHAR(32) NOT NULL,
    required_permission VARCHAR(64) NOT NULL,
    status              VARCHAR(16) NOT NULL DEFAULT 'pending',
    requested_by        BIGINT      REFERENCES users(id) ON DELETE SET NULL,
    decided_by          BIGINT      REFERENCES users(id) ON DELETE SET NULL,
    comment             TEXT,
    decided_at          TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX uq_change_approval_pending ON change_approvals (change_id, approval_type) WHERE status = 'pending';
CREATE INDEX idx_change_approval_status ON change_approvals (status, approval_type);
CREATE INDEX idx_change_approval_change ON change_approvals (change_id);

CREATE TABLE change_events (
    id          BIGSERIAL PRIMARY KEY,
    change_id   BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    actor_type  VARCHAR(16) NOT NULL,
    actor_id    BIGINT      REFERENCES users(id) ON DELETE SET NULL,
    action      VARCHAR(64) NOT NULL,
    from_status VARCHAR(32),
    to_status   VARCHAR(32),
    payload     JSONB       NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_change_event_change_time ON change_events (change_id, created_at);

CREATE TABLE slo_configs (
    id              BIGSERIAL PRIMARY KEY,
    business_app_id BIGINT       NOT NULL REFERENCES cmdb_business_apps(id) ON DELETE CASCADE,
    target          NUMERIC(6,5) NOT NULL CHECK (target > 0 AND target < 1),
    window_type     VARCHAR(32)  NOT NULL DEFAULT 'calendar_month',
    measurement     VARCHAR(32)  NOT NULL DEFAULT 'downtime_minutes',
    query_config    JSONB        NOT NULL DEFAULT '{}',
    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX uq_slo_config_enabled_app ON slo_configs (business_app_id) WHERE enabled = TRUE;

CREATE TABLE quota_usages (
    id          BIGSERIAL PRIMARY KEY,
    quota_key   VARCHAR(64) NOT NULL,
    usage_date  DATE        NOT NULL,
    change_id   BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_quota_usage UNIQUE (quota_key, usage_date, change_id)
);
CREATE INDEX idx_quota_usage_key_date ON quota_usages (quota_key, usage_date);

CREATE TABLE change_analyses (
    id             BIGSERIAL PRIMARY KEY,
    change_id      BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    analysis_type  VARCHAR(32) NOT NULL,
    status         VARCHAR(16) NOT NULL DEFAULT 'pending',
    result         JSONB       NOT NULL DEFAULT '{}',
    model_name     VARCHAR(128),
    prompt_version VARCHAR(128),
    error_message  TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_change_analysis_change_time ON change_analyses (change_id, created_at DESC);

CREATE TABLE change_ticket_links (
    id            BIGSERIAL PRIMARY KEY,
    change_id     BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    ticket_id     BIGINT      NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    relation_type VARCHAR(32) NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_change_ticket_link UNIQUE (change_id, ticket_id, relation_type)
);

CREATE TABLE change_executions (
    id           BIGSERIAL PRIMARY KEY,
    change_id    BIGINT      NOT NULL REFERENCES change_requests(id) ON DELETE CASCADE,
    provider     VARCHAR(32) NOT NULL,
    rollout_mode VARCHAR(16) NOT NULL DEFAULT 'full',
    external_ref VARCHAR(256) NOT NULL,
    external_url VARCHAR(512),
    status       VARCHAR(16) NOT NULL DEFAULT 'running',
    gray_percent INT,
    summary      TEXT,
    metadata     JSONB       NOT NULL DEFAULT '{}',
    started_at   TIMESTAMPTZ,
    finished_at  TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_change_execution_change       ON change_executions (change_id);
CREATE INDEX idx_change_execution_external_ref ON change_executions (external_ref);

CREATE TABLE change_execution_events (
    id           BIGSERIAL PRIMARY KEY,
    execution_id BIGINT      NOT NULL REFERENCES change_executions(id) ON DELETE CASCADE,
    status       VARCHAR(16) NOT NULL,
    gray_percent INT,
    summary      TEXT,
    report_url   VARCHAR(512),
    payload      JSONB       NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_change_execution_event_exec ON change_execution_events (execution_id, created_at);

-- ============================================================================
-- 触发器：自动维护 updated_at
-- ============================================================================

CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOR tbl IN
        SELECT unnest(ARRAY[
            'users', 'roles', 'permissions',
            'cmdb_model_categories', 'cmdb_models', 'cmdb_model_fields',
            'cmdb_option_sets', 'cmdb_resources', 'cmdb_business_apps',
            'cmdb_tag_definitions', 'cmdb_resource_tags', 'cmdb_sync_tasks',
            'tickets',
            'credentials', 'job_gateways',
            'runbooks', 'job_executions', 'job_steps',
            'change_freezes',
            'ticket_catalog', 'ticket_groups', 'oncall_schedules',
            'monitoring_sources', 'alert_events', 'alert_rules', 'alert_mutes',
            'notify_channels',
            'change_requests', 'change_impact_targets', 'verification_stages',
            'change_approvals', 'slo_configs', 'change_analyses', 'change_executions'
        ])
    LOOP
        EXECUTE format(
            'CREATE TRIGGER trg_%s_updated_at
             BEFORE UPDATE ON %I
             FOR EACH ROW EXECUTE FUNCTION update_updated_at()',
            tbl, tbl
        );
    END LOOP;
END $$;

-- ============================================================================
-- 种子数据：预置角色 + 权限
-- ============================================================================

-- 预置角色
INSERT INTO roles (code, name, description, is_system) VALUES
('admin',    '管理员',     '超级管理员，拥有所有权限',   TRUE),
('operator', '运维操作员', '可执行部署、管理主机等操作', TRUE),
('viewer',   '只读查看',   '只能查看资源，不能修改',     TRUE),
('auditor',  '审计员',     '可查看全部数据和审计日志',   TRUE)
ON CONFLICT (code) DO NOTHING;

-- 预置服务目录：故障告警（告警自动开单专用归属，alert_service 按名称「系统告警」定位）
-- + 通用兑底（目录必填后接住杂项单）；name UNIQUE，重复执行幂等
INSERT INTO ticket_catalog (name, difficulty, default_risk, default_type, is_active, sort_order) VALUES
('故障告警', 'simple', 'low', 'incident', TRUE, 900),
('通用申请', 'simple', 'low', 'general',  TRUE, 910)
ON CONFLICT (name) DO NOTHING;

INSERT INTO ticket_catalog (name, parent_id, difficulty, default_risk, default_type, is_active, sort_order)
SELECT '系统告警', c.id, 'simple', 'low', 'incident', TRUE, 0
FROM ticket_catalog c WHERE c.name = '故障告警'
ON CONFLICT (name) DO NOTHING;

INSERT INTO ticket_catalog (name, parent_id, difficulty, default_risk, default_type, is_active, sort_order)
SELECT '其他事项', c.id, 'simple', 'low', 'general', TRUE, 0
FROM ticket_catalog c WHERE c.name = '通用申请'
ON CONFLICT (name) DO NOTHING;

-- 预置权限（host/deploy/playbook/credential/task 为保留码，对应模块 v2 落地后启用）
INSERT INTO permissions (code, name) VALUES
('host:list',          '查看主机列表'),
('host:get',           '查看主机详情'),
('host:create',        '创建主机'),
('host:update',        '更新主机'),
('host:delete',        '删除主机'),
('host_group:list',    '查看主机组列表'),
('host_group:create',  '创建主机组'),
('host_group:update',  '更新主机组'),
('host_group:delete',  '删除主机组'),
('deploy:list',        '查看部署列表'),
('deploy:get',         '查看部署详情'),
('deploy:execute',     '执行部署'),
('deploy:cancel',      '取消部署'),
('playbook:list',      '查看 Playbook 列表'),
('playbook:create',    '创建 Playbook'),
('playbook:update',    '更新 Playbook'),
('playbook:delete',    '删除 Playbook'),
('credential:list',    '查看凭据列表'),
('credential:get',     '查看凭据详情与引用反查（轮换前看影响面）'),
('credential:create',  '创建凭据'),
('credential:update',  '更新凭据'),
('credential:delete',  '删除凭据'),
('gateway:list',       '查看中转网关与主机可达性'),
('gateway:get',        '查看中转网关详情'),
('gateway:create',     '创建中转网关'),
('gateway:update',     '更新中转网关'),
('gateway:delete',     '删除中转网关'),
('task:list',          '查看任务列表'),
('task:get',           '查看任务详情'),
('task:create',        '创建任务'),
('task:cancel',        '取消任务'),
('user:list',          '查看用户列表'),
('user:create',        '创建用户'),
('user:update',        '更新用户'),
('user:delete',        '删除用户'),
('user:assign_role',   '分配角色'),
('role:list',          '查看角色列表'),
('role:create',        '创建角色'),
('role:update',        '更新角色'),
('role:delete',        '删除角色'),
('audit:list',         '查看审计日志'),
('audit:get',          '查看审计详情'),
('tag:list',           '查看标签列表'),
('tag:create',         '创建标签'),
('tag:update',         '更新标签'),
('tag:delete',         '删除标签'),
('cmdb_model:list',        '查看 CMDB 模型'),
('cmdb_model:create',      '创建 CMDB 模型'),
('cmdb_model:update',      '更新 CMDB 模型'),
('cmdb_model:delete',      '删除 CMDB 模型'),
('cmdb_resource:list',     '查看 CMDB 资源列表'),
('cmdb_resource:get',      '查看 CMDB 资源详情'),
('cmdb_resource:create',   '创建 CMDB 资源'),
('cmdb_resource:update',   '更新 CMDB 资源'),
('cmdb_resource:delete',   '删除 CMDB 资源'),
('cmdb_tag:list',          '查看 CMDB 标签'),
('cmdb_tag:create',        '创建 CMDB 标签'),
('cmdb_tag:update',        '更新 CMDB 标签'),
('cmdb_tag:delete',        '删除 CMDB 标签'),
('cmdb_app:list',          '查看 CMDB 业务应用'),
('cmdb_app:create',        '创建 CMDB 业务应用'),
('cmdb_app:update',        '更新 CMDB 业务应用'),
('cmdb_app:delete',        '删除 CMDB 业务应用'),
('cmdb_change:list',       '查看 CMDB 变更记录'),
('cmdb_sync_task:list',    '查看同步任务列表'),
('cmdb_sync_task:create',  '创建同步任务'),
('cmdb_sync_task:update',  '更新同步任务'),
('cmdb_sync_task:delete',  '删除同步任务'),
('ticket:list',    '查看工单'),
('ticket:create',  '创建工单'),
('ticket:update',  '更新工单'),
('ticket:assign',  '指派工单'),
('ticket:delete',  '删除工单'),
('ticket:approve', '审批工单'),
('ticket:attachment', '上传/删除工单附件'),
('runbook:list',   '查看 Runbook 列表'),
('runbook:get',    '查看 Runbook 详情'),
('runbook:create', '创建 Runbook'),
('runbook:update', '更新 Runbook'),
('runbook:delete', '删除 Runbook'),
('job:list',       '查看任务执行列表'),
('job:get',        '查看任务执行详情'),
('job:create',     '创建并下发任务'),
('job:cancel',     '取消任务'),
('change_freeze:list',   '查看变更封禁窗口'),
('change_freeze:create', '创建变更封禁窗口'),
('change_freeze:delete', '删除变更封禁窗口'),
('ticket_catalog:list',   '查看服务目录'),
('ticket_catalog:create', '创建服务目录项'),
('ticket_catalog:update', '更新服务目录项'),
('ticket_catalog:delete', '删除服务目录项'),
('ticket_group:list',     '查看处理组'),
('ticket_group:create',   '创建处理组'),
('ticket_group:update',   '更新处理组'),
('ticket_group:delete',   '删除处理组'),
('oncall:list',           '查看值班表'),
('oncall:create',         '创建值班排班'),
('oncall:update',         '更新值班排班'),
('oncall:delete',         '删除值班排班'),
('alert:list',            '查看告警事件与规则映射'),
('alert:create',          '创建告警规则映射'),
('alert:update',          '更新告警规则映射'),
('alert:delete',          '删除告警规则映射'),
('monitoring_source:list',   '查看监控数据源'),
('monitoring_source:create', '创建监控数据源'),
('monitoring_source:update', '更新监控数据源'),
('monitoring_source:delete', '删除监控数据源'),
('notify_channel:list',   '查看通知渠道'),
('notify_channel:create', '创建通知渠道'),
('notify_channel:update', '更新通知渠道'),
('notify_channel:delete', '删除通知渠道'),
('alert_mute:list',   '查看告警屏蔽规则'),
('alert_mute:create', '创建告警屏蔽规则'),
('alert_mute:update', '更新告警屏蔽规则'),
('alert_mute:delete', '删除告警屏蔽规则'),
('alert:claim',       '认领告警事件与标注处置结论'),
('change:list',          '查看变更列表/详情/时间线/审批记录'),
('change:create',        '创建变更/门禁预检'),
('change:update',        '维护变更影响对象/申请解冻/插队'),
('change:cancel',        '取消变更'),
('change:approve',       '高风险变更审批'),
('change:unfreeze',      '变更解冻特批审批'),
('change:priority_jump', '高优先级插队审批'),
('change:retro',         '紧急变更事后补录审批'),
('change:operate',       '重新裁决/灰度推进/手动操作'),
('change:manage',        '变更管理操作（强制取消/关联执行等）'),
('change_slo:list',      '查看变更 SLO 配置'),
('change_slo:create',    '创建变更 SLO 配置'),
('change_slo:update',    '更新变更 SLO 配置'),
('change_slo:delete',    '删除变更 SLO 配置')
ON CONFLICT (code) DO NOTHING;

-- admin 角色分配所有权限（须在全部权限插入后执行）
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r, permissions p
WHERE r.code = 'admin'
ON CONFLICT DO NOTHING;

-- operator 角色分配操作类权限（排除用户/角色管理）
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r, permissions p
WHERE r.code = 'operator'
  AND p.code NOT LIKE 'user:%'
  AND p.code NOT LIKE 'role:%'
  AND p.code NOT IN ('change:unfreeze', 'change:manage')
ON CONFLICT DO NOTHING;

-- viewer 角色分配所有 list + get 权限（含创建工单：提交工单是自助行为，不属于资源修改）
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r, permissions p
WHERE r.code = 'viewer'
  AND (p.code LIKE '%:list' OR p.code LIKE '%:get' OR p.code = 'ticket:create')
ON CONFLICT DO NOTHING;

-- auditor 角色分配所有 list + get + audit 权限
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r, permissions p
WHERE r.code = 'auditor'
  AND (p.code LIKE '%:list' OR p.code LIKE '%:get' OR p.code LIKE 'audit:%')
ON CONFLICT DO NOTHING;

-- ============================================================================
-- CMDB 预置数据
-- ============================================================================

-- 公共选项库预置数据
INSERT INTO cmdb_option_sets (code, name, options) VALUES
('resource_status', '资源状态', '[{"label":"运行中","value":"running","color":"green"},{"label":"已停止","value":"stopped","color":"red"},{"label":"维护中","value":"maintenance","color":"orange"},{"label":"未知","value":"unknown","color":"gray"}]'),
('env_type', '环境类型', '[{"label":"生产","value":"production"},{"label":"预发","value":"staging"},{"label":"测试","value":"test"},{"label":"开发","value":"dev"}]'),
('cloud_provider', '云厂商', '[{"label":"阿里云","value":"aliyun"},{"label":"AWS","value":"aws"},{"label":"GCP","value":"gcp"},{"label":"K8s","value":"k8s"}]')
ON CONFLICT (code) DO NOTHING;

-- 预置系统标签
INSERT INTO cmdb_tag_definitions (tag_key, name, category, value_type, allowed_values) VALUES
('env',   '环境',     'system', 'enum',   '["production","staging","dev","test"]'),
('app',   '归属应用', 'system', 'string', NULL),
('team',  '所属团队', 'system', 'string', NULL),
('owner', '负责人',   'system', 'string', NULL)
ON CONFLICT (tag_key) DO NOTHING;
