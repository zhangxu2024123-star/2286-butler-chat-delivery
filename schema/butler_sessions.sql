-- 管家对话会话表（butler_sessions）
-- 一张会话对应会员在小程序里发起的一次管家对话；同一会员同时只能有 1 个 active 会话。
-- 字段口径见工单【本单范围】：7 个统一字段 + member_id / entry_page / entry_context /
-- status / last_message_at / handoff_id。

CREATE TABLE butler_sessions (
    id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id          uuid        NOT NULL,
    site_id         uuid,
    created_at      timestamptz NOT NULL DEFAULT now(),
    created_by      uuid,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    deleted_at      timestamptz,

    member_id       uuid        NOT NULL,
    -- 发起对话时所在页面路径，例如 pages/event/detail
    entry_page      varchar(255) NOT NULL,
    -- 页面上下文：只存 event_id / resource_id 这类标识，不存页面正文
    entry_context   jsonb       NOT NULL DEFAULT '{}'::jsonb,
    status          varchar(16) NOT NULL DEFAULT 'active',
    last_message_at timestamptz,
    -- 转人工后关联的交接单（本单不建该表，先留字段）
    handoff_id      uuid,

    CONSTRAINT ck_butler_sessions_status
        CHECK (status IN ('active', 'closed')),
    CONSTRAINT ck_butler_sessions_entry_context_object
        CHECK (jsonb_typeof(entry_context) = 'object'),
    CONSTRAINT ck_butler_sessions_entry_page_not_blank
        CHECK (length(btrim(entry_page)) > 0)
);

-- 同一会员同时只能有 1 个 active 会话：部分唯一索引（软删除的不占位）
CREATE UNIQUE INDEX uq_butler_sessions_member_active
    ON butler_sessions (member_id)
    WHERE status = 'active' AND deleted_at IS NULL;

-- 会员维度的会话列表（PostgreSQL 的 B-tree 可双向扫描，不必建 DESC 索引）
CREATE INDEX ix_butler_sessions_member_created
    ON butler_sessions (member_id, created_at);

-- 注释与 ORM（app/models.py 的 comment=）保持一致，否则 alembic check 会报漂移
COMMENT ON TABLE  butler_sessions IS '管家对话会话：同一会员同时只能有 1 个 active 会话';
COMMENT ON COLUMN butler_sessions.entry_page IS '发起对话时所在页面路径，如 pages/event/detail';
COMMENT ON COLUMN butler_sessions.entry_context IS '页面上下文，只存 event_id / resource_id 这类标识，不存页面正文';
COMMENT ON COLUMN butler_sessions.handoff_id IS '转人工后关联的交接单；本单不建该表，先留字段';
