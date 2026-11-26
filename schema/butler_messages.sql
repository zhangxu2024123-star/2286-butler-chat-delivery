-- 管家对话消息表（butler_messages）
-- 一条消息属于一个会话；AI 草稿未经人工复核（approved / edited）不得对会员可见，
-- 这条业务规则由 CHECK 约束在库层面强制，不依赖应用层自觉。

CREATE TABLE butler_messages (
    id                uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id            uuid        NOT NULL,
    site_id           uuid,
    created_at        timestamptz NOT NULL DEFAULT now(),
    created_by        uuid,
    updated_at        timestamptz NOT NULL DEFAULT now(),
    deleted_at        timestamptz,

    session_id        uuid        NOT NULL,
    role              varchar(16) NOT NULL,
    content           text        NOT NULL,
    source_type       varchar(16) NOT NULL,
    review_status     varchar(16) NOT NULL,
    reviewed_by       uuid,
    reviewed_at       timestamptz,
    -- 引用的知识条目：[{"id": "...", "title": "..."}]
    citations         jsonb       NOT NULL DEFAULT '[]'::jsonb,
    visible_to_member boolean     NOT NULL DEFAULT false,

    CONSTRAINT ck_butler_messages_role
        CHECK (role IN ('member', 'butler', 'system')),
    CONSTRAINT ck_butler_messages_source_type
        CHECK (source_type IN ('kb_answer', 'ai_draft', 'staff_reply', 'system')),
    CONSTRAINT ck_butler_messages_review_status
        CHECK (review_status IN
               ('not_required', 'pending', 'approved', 'rejected', 'edited')),
    -- content 不超过 2000 字（按字符计，不按字节）
    CONSTRAINT ck_butler_messages_content_len
        CHECK (char_length(content) BETWEEN 1 AND 2000),
    -- 核心业务约束：ai_draft 且未通过复核（approved / edited）时，不得对会员可见
    CONSTRAINT ck_butler_messages_ai_draft_needs_review
        CHECK (source_type <> 'ai_draft'
               OR review_status IN ('approved', 'edited')
               OR visible_to_member = false),
    CONSTRAINT ck_butler_messages_citations_array
        CHECK (jsonb_typeof(citations) = 'array'),
    -- 显式命名外键，避免 PG 自动生成 butler_messages_session_id_fkey 这种不可预测的名字
    CONSTRAINT fk_butler_messages_session
        FOREIGN KEY (session_id) REFERENCES butler_sessions (id) ON DELETE CASCADE
);

-- 消息拉取：按会话 + 时间顺序翻页
CREATE INDEX ix_butler_messages_session_created
    ON butler_messages (session_id, created_at);

-- 工作台复核队列：按复核状态 + 时间
CREATE INDEX ix_butler_messages_review_created
    ON butler_messages (review_status, created_at);

-- 注释与 ORM（app/models.py 的 comment=）保持一致，否则 alembic check 会报漂移
COMMENT ON TABLE  butler_messages IS '管家对话消息：AI 草稿未复核不得对会员可见';
COMMENT ON COLUMN butler_messages.content IS '消息正文，不超过 2000 字（char_length 计）';
COMMENT ON COLUMN butler_messages.citations IS '引用的知识条目：[{"id": "...", "title": "..."}]';
