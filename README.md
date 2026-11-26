# 管家对话数据表：会话、消息与复核状态模型及迁移（S3-MINI-078）

会员空间平台 · 会员小程序 v1 阶段的一张业务底座工单：建 `butler_sessions`（一次管家对话）
与 `butler_messages`（对话消息）两张表，附 Alembic 迁移（含 downgrade）与**约束单元测试**。

本单的核心不是「建两张表」，而是把三条业务规则**沉到数据库层面**，让应用层绕过也绕不过去：

1. **AI 草稿未经复核不得对会员可见** —— `CHECK` 约束
2. **同一会员同时只能有 1 个进行中的会话** —— 部分唯一索引
3. **复核队列必须走得动** —— `(review_status, created_at)` 索引，并在真实数据分布下验证命中

> 全部用例（44 个）跑在**真实 PostgreSQL 16 + 真实 alembic 迁移**上，不 mock 数据库；
> 实测输出见 `evidence/`。

---

## 1 交付内容

| 文件 | 说明 |
|---|---|
| `schema/butler_sessions.sql` | `butler_sessions` 建表 DDL（**唯一来源**，迁移与文档共用） |
| `schema/butler_messages.sql` | `butler_messages` 建表 DDL（含 CHECK、FK 级联、两个索引） |
| `app/enums.py` | 4 组枚举：会话状态 / 消息角色 / 来源类型 / 复核状态 |
| `app/models.py` | SQLAlchemy 2 ORM 映射，7 个统一字段抽成 `BaseModel` |
| `alembic/versions/20261126_01_butler_chat.py` | 迁移，直接读取上面两份 DDL；`downgrade()` 反序删表 |
| `tests/` | 44 个用例：约束 28 / 索引 4 / 迁移 12 |
| `scripts/demo_explain.py` | 复现验收第 4 条：灌 6000 条后打印两条查询的 EXPLAIN |
| `evidence/` | 实测证据：环境、迁移往返、`alembic check`、表结构、EXPLAIN、测试输出 |
| `docs/PR.md` | 变更说明与对接点，可直接贴进 PR |

## 2 验收标准对照

| # | 验收标准 | 实现 | 证据 |
|---|---|---|---|
| 1 | 迁移可升可降，`alembic check` 无漂移 | `upgrade()` 读 `schema/*.sql`；`downgrade()` 反序 DROP；`env.py` 的 `target_metadata` 指向 ORM metadata，因此 `check` 能真正比对结构；SQL 里的 `COMMENT ON` 与 ORM 的 `comment=` 逐条对齐 | `evidence/alembic.txt`（downgrade 后只剩 `alembic_version` → upgrade 后 3 表 → `No new upgrade operations detected`）<br>`test_migration.py::test_迁移可回滚再升级`、`test_alembic_check_无漂移` |
| 2 | `ai_draft + pending + visible_to_member=true` 被 CHECK 拒绝（有测试） | `ck_butler_messages_ai_draft_needs_review`：`source_type <> 'ai_draft' OR review_status IN ('approved','edited') OR visible_to_member = false` | `test_constraints.py::test_ai草稿待复核且对会员可见被拒绝`（断言异常里带约束名）<br>另有 rejected 场景、approved/edited 放行、状态流转共 6 个用例 |
| 3 | 同一会员插入第二个 active 会话失败（有测试） | 部分唯一索引 `uq_butler_sessions_member_active ON (member_id) WHERE status='active' AND deleted_at IS NULL` | `test_constraints.py::test_同一会员第二个active会话失败`<br>另验「关闭后可开新」「软删不占位」「多会员各自持有」共 5 个用例 |
| 4 | `review_status=pending` + 时间查复核队列时 EXPLAIN 使用索引 | `ix_butler_messages_review_created (review_status, created_at)`、`ix_butler_messages_session_created (session_id, created_at)` | `evidence/explain.txt`：6000 条（pending 120 条 = 2%）下 `Index Scan using ix_butler_messages_review_created`，Execution 0.041 ms<br>`test_index.py` 4 个用例断言计划里出现索引名且不是 Seq Scan |

## 3 两张表

### 3.1 统一字段（7 个，两表都有）

`id`（uuid，`gen_random_uuid()`）、`org_id`、`site_id`、`created_at`、`created_by`、
`updated_at`、`deleted_at`（软删除，NULL = 未删）。

### 3.2 `butler_sessions`

业务列：`member_id`、`entry_page`(varchar 255)、`entry_context`(jsonb)、
`status`(active/closed)、`last_message_at`、`handoff_id`。

- **同一会员同时只能有 1 个 active 会话**：
  `uq_butler_sessions_member_active UNIQUE (member_id) WHERE status='active' AND deleted_at IS NULL`
  —— 用**部分唯一索引**而不是普通唯一约束，这样「已关闭」和「已软删」的历史会话不占位，
  同一个人可以反复发起新会话；
- `entry_context` 只存 `event_id` / `resource_id` 这类标识，**不存页面正文**（工单明确要求，
  避免把页面内容快照进库）；CHECK 只保证它是 object，键名约束放应用侧；
- CHECK：`status` 两值、`jsonb_typeof(entry_context) = 'object'`、`entry_page` 非空白串；
- 索引：`(member_id, created_at)`，供小程序「我的咨询」列表。

### 3.3 `butler_messages`

业务列：`session_id`(FK→`butler_sessions.id` **ON DELETE CASCADE**)、`role`(member/butler/system)、
`content`(text)、`source_type`(kb_answer/ai_draft/staff_reply/system)、
`review_status`(not_required/pending/approved/rejected/edited)、`reviewed_by`、`reviewed_at`、
`citations`(jsonb)、`visible_to_member`(bool)。

**核心约束（本单的重点）**

```sql
CONSTRAINT ck_butler_messages_ai_draft_needs_review CHECK (
    source_type <> 'ai_draft'
    OR review_status IN ('approved', 'edited')
    OR visible_to_member = false
)
```

写成「或」而不是「且」，是为了让空值语义明确、也让不满足前提的行直接通过：

| source_type | review_status | visible_to_member | 结果 |
|---|---|---|---|
| `ai_draft` | `pending` | `true` | ❌ 拒绝 |
| `ai_draft` | `rejected` | `true` | ❌ 拒绝 |
| `ai_draft` | `pending` | `false` | ✅ 通过（草稿待在队列里） |
| `ai_draft` | `approved` / `edited` | `true` | ✅ 通过 |
| `kb_answer` / `staff_reply` | `not_required` | `true` | ✅ 通过（不受该约束限制） |

其余约束：`content` 长度 1–2000（`char_length`，按字符不按字节）、`role`/`source_type`/
`review_status` 取值、`jsonb_typeof(citations) = 'array'`。

索引：`(session_id, created_at)` 消息拉取、`(review_status, created_at)` 工作台复核队列。

## 4 环境

```
Python      3.11.18
PostgreSQL  16.16
SQLAlchemy  2.0.58
psycopg     3.3.9
Alembic     1.20.1
pytest      9.2.0
```

依赖清单见 `requirements.txt`。连接串只从环境变量读取，**不写进代码、不写进 `alembic.ini`**：

```bash
export DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db'
```

## 5 怎么跑

```bash
pip install -r requirements.txt

# 1) 建表
python -m alembic upgrade head

# 2) 测试（44 个，需要连得上 DATABASE_URL）
python -m pytest -q

# 3) 验收第 4 条的索引证据（表空会先灌 6000 条样例）
python scripts/demo_explain.py

# 4) 迁移自检
python -m alembic check          # 期望 No new upgrade operations detected
python -m alembic downgrade base # 回滚
python -m alembic upgrade head   # 再升级
```

> `pytest` 跑完会自动 `downgrade base` 清理，**用例可重复执行**，不会在库里留下数据。
> 这也意味着跑完测试若要继续用库，需再执行一次 `alembic upgrade head`。

## 6 测试说明

| 文件 | 用例数 | 覆盖 |
|---|---|---|
| `tests/test_constraints.py` | 28 | 验收第 2、3 条；CHECK 正反例（ai_draft 6 例）；部分唯一索引 5 例；枚举取值 4 例；内容长度边界（2000 / 2001 / 空）；JSONB 形态；FK 级联；默认值 |
| `tests/test_migration.py` | 12 | 迁移往返；`alembic check` 无漂移；版本号；两表存在；7 个统一字段；字段类型与长度；9 个 CHECK 存在；4 个索引存在；部分唯一索引的 `WHERE` 子句；FK `ON DELETE CASCADE`；DDL 不内联在迁移里；枚举取值 SQL 与代码一致 |
| `tests/test_index.py` | 4 | 验收第 4 条：灌 6000 条并 ANALYZE 后，复核队列查询命中 review 索引、不是 Seq Scan；按会话拉消息命中 session 索引；数据分布自检（pending 占比 < 10%） |

没有 `DATABASE_URL` 时，真库用例自动 skip（不会 error）。

## 7 对接点（给相邻工单）

| 方向 | 对接内容 |
|---|---|
| 会员小程序端 | 发起对话时写 `entry_page` + `entry_context`（只放 id）；拉消息走 `(session_id, created_at)` |
| 管家工作台 | 复核队列按 `review_status='pending'` + `created_at` 翻页；复核后写 `reviewed_by` / `reviewed_at`，并把 `review_status` 改为 `approved` / `edited`，**同一事务内**再放开 `visible_to_member` |
| AI 草稿生成 | 一律以 `source_type='ai_draft'` + `review_status='pending'` + `visible_to_member=false` 落库，不要先可见再改 |
| 知识库模块 | `citations` 存 `[{"id","title"}]`，只存 id 与标题，不存正文快照 |
| 客服/转人工 | `handoff_id` 预留，本单不建交接表；转人工后把会话 `status` 改 `closed` 再开新会话 |
| 鉴权/租户 | `org_id` 由网关注入，业务代码不要自己生成 |

## 8 边界与假设

- 只使用**虚构数据**（会话内容、知识条目 id 均为编造），交付物中不出现客户名称；
- 依赖其他工单的表（会员、活动、资源）一律**只存外键值 + 桩**，不反向建 FK，避免跨模块耦合；
- 时间统一 `timestamptz`（UTC 存储），展示层按 `org_id` 的时区渲染；
- 「同一会员只能有 1 个 active 会话」的口径是**软删除不算占用**；若业务上要求软删也占位，
  把索引的 `AND deleted_at IS NULL` 去掉即可，用例 `test_软删的active会话不占位` 需同步改；
- `entry_context` 的键名白名单（只允许 `event_id` / `resource_id`）属应用侧校验，
  DDL 只保证是 JSON object —— 数据库里放什么键 AI 侧无法穷举，硬编码 CHECK 反而会挡住后续扩展。

## 9 回滚

```bash
python -m alembic downgrade base   # 先删 butler_messages，再删 butler_sessions
```

`downgrade()` 只 DROP 本单新建的两张表，不动平台既有表；外键 `ON DELETE CASCADE`
保证删会话时消息一并清理。
