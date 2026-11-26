# PR：管家对话数据表：会话、消息与复核状态（S3-MINI-078）

## 变更概览

新增两张业务表与配套迁移，把「AI 草稿未复核不得对会员可见」「同一会员只能有 1 个进行中会话」
两条规则下沉为数据库约束，并保证工作台复核队列的查询走索引。

**本 PR 不改动任何既有表**，只新增：

| 类型 | 对象 |
|---|---|
| 表 | `butler_sessions`、`butler_messages` |
| 迁移 | `20261126_01_butler_chat`（含 `downgrade`） |
| 索引 | `uq_butler_sessions_member_active`（部分唯一）<br>`ix_butler_sessions_member_created`<br>`ix_butler_messages_session_created`<br>`ix_butler_messages_review_created` |
| CHECK | 9 个（见下） |

## 数据库变更

### `butler_sessions`

```sql
CREATE TABLE butler_sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    site_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    member_id uuid NOT NULL,
    entry_page varchar(255) NOT NULL,          -- 如 pages/event/detail
    entry_context jsonb NOT NULL DEFAULT '{}', -- 只存 event_id / resource_id
    status varchar(16) NOT NULL DEFAULT 'active',
    last_message_at timestamptz,
    handoff_id uuid
);

CREATE UNIQUE INDEX uq_butler_sessions_member_active
    ON butler_sessions (member_id)
    WHERE status = 'active' AND deleted_at IS NULL;
```

### `butler_messages`

```sql
CREATE TABLE butler_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    -- 7 个统一字段同上
    session_id uuid NOT NULL,
    role varchar(16) NOT NULL,               -- member / butler / system
    content text NOT NULL,                   -- 1~2000 字
    source_type varchar(16) NOT NULL,        -- kb_answer / ai_draft / staff_reply / system
    review_status varchar(16) NOT NULL,      -- not_required / pending / approved / rejected / edited
    reviewed_by uuid,
    reviewed_at timestamptz,
    citations jsonb NOT NULL DEFAULT '[]',   -- [{"id","title"}]
    visible_to_member boolean NOT NULL DEFAULT false,
    CONSTRAINT fk_butler_messages_session
        FOREIGN KEY (session_id) REFERENCES butler_sessions (id) ON DELETE CASCADE
);
```

### 关键约束：AI 草稿未复核不可见

```sql
CONSTRAINT ck_butler_messages_ai_draft_needs_review CHECK (
    source_type <> 'ai_draft'
    OR review_status IN ('approved', 'edited')
    OR visible_to_member = false
)
```

为什么放在库里而不是只在应用层校验：AI 回复链路有多个写入方（小程序、工作台、后台任务），
任何一处漏判都会把未经人工确认的内容直接推给会员。放在 CHECK 上，**谁都绕不过去**，
而且违规写入会立即报错，能在测试和联调阶段就暴露。

## 验收标准对照

| # | 标准 | 结果 | 证据 |
|---|---|---|---|
| 1 | 迁移可升可降，`alembic check` 无漂移 | ✅ | `evidence/alembic.txt`：downgrade 后仅剩 `alembic_version`，upgrade 后 3 张表；`No new upgrade operations detected` |
| 2 | `ai_draft + pending + visible_to_member=true` 被拒绝 | ✅ | `test_ai草稿待复核且对会员可见被拒绝`，异常信息含 `ck_butler_messages_ai_draft_needs_review` |
| 3 | 同一会员第二个 active 会话失败 | ✅ | `test_同一会员第二个active会话失败`，异常信息含 `uq_butler_sessions_member_active` |
| 4 | 复核队列查询 EXPLAIN 走索引 | ✅ | `evidence/explain.txt`：6000 条 / pending 120 条（2%）下 `Index Scan using ix_butler_messages_review_created`，Execution Time 0.041 ms |

## 测试结果

```
$ python -m pytest -q
44 passed in 8.96s        # 复跑：44 passed in 10.65s
```

- 约束 28 例（含验收 2、3）
- 索引 4 例（含验收 4）
- 迁移 12 例（含验收 1）

全部跑在真实 PostgreSQL 16 + 真实 alembic 迁移上，未 mock 数据库。
pytest 结束时自动 `downgrade base`，用例可重复执行。

## 对接点

| 方向 | 需要做什么 |
|---|---|
| 小程序端 | 发起对话写 `entry_page` + `entry_context`（只放 id）；消息列表按 `(session_id, created_at)` 翻页 |
| 管家工作台 | 复核队列查 `review_status='pending'` 按 `created_at` 排序；复核动作要在**同一事务**内改 `review_status` 与 `visible_to_member` |
| AI 草稿 | 一律以 `ai_draft` + `pending` + `visible_to_member=false` 落库 |
| 知识库 | `citations` 只存 `id` 与 `title`，不存正文快照 |
| 转人工 | 本单只预留 `handoff_id`，不建交接表；转人工后把会话置 `closed` |
| 鉴权 | `org_id` 由网关注入 |

## 需要注意的取舍

1. **部分唯一索引带 `deleted_at IS NULL`**：软删除的历史会话不占用「1 个 active」名额。
   若后续业务要求软删也占位，去掉该条件即可（需同步改一个用例）。
2. **`entry_context` 只校验是 JSON object**，键名白名单（只允许 `event_id` / `resource_id`）
   放在应用侧。数据库里硬编码键名白名单会挡住后续新增页面参数。
3. **`content` 用 `char_length` 限制 2000 字**（按字符而非字节），中文不会因编码被误判。

## 回滚

```bash
python -m alembic downgrade base
```

只 DROP 本 PR 新增的两张表，不影响既有表。
