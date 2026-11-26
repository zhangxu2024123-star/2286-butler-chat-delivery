"""验收标准第 1 条：迁移 upgrade / downgrade 均成功，alembic check 无漂移。

顺带核对结构细节：统一七字段、字段类型、约束与索引是否真的建出来了。

真库用例（PostgreSQL 16），需要 ``DATABASE_URL``。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

UNIFIED = {"id", "org_id", "site_id", "created_at", "created_by", "updated_at", "deleted_at"}

SESSION_COLUMNS = UNIFIED | {
    "member_id", "entry_page", "entry_context", "status", "last_message_at", "handoff_id",
}
MESSAGE_COLUMNS = UNIFIED | {
    "session_id", "role", "content", "source_type", "review_status", "reviewed_by",
    "reviewed_at", "citations", "visible_to_member",
}

TABLES = ("butler_sessions", "butler_messages")

CHECKS = {
    "ck_butler_sessions_status",
    "ck_butler_sessions_entry_context_object",
    "ck_butler_sessions_entry_page_not_blank",
    "ck_butler_messages_role",
    "ck_butler_messages_source_type",
    "ck_butler_messages_review_status",
    "ck_butler_messages_content_len",
    "ck_butler_messages_ai_draft_needs_review",
    "ck_butler_messages_citations_array",
}

INDEXES = {
    "uq_butler_sessions_member_active",
    "ix_butler_sessions_member_created",
    "ix_butler_messages_session_created",
    "ix_butler_messages_review_created",
}


def columns(conn, table: str) -> set[str]:
    rows = conn.exec_driver_sql(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s",
        (table,),
    ).fetchall()
    return {r[0] for r in rows}


# ------------------------------------------------------------------ 迁移往返

def test_迁移可回滚再升级(alembic_cli, engine):
    """downgrade base → upgrade head → downgrade base → upgrade head，全程无异常。"""
    try:
        r = alembic_cli("downgrade", "base")
        assert r.returncode == 0, r.stderr
        with engine.connect() as c:
            assert columns(c, "butler_sessions") == set(), "downgrade 后表应已删除"
            assert columns(c, "butler_messages") == set()

        r = alembic_cli("upgrade", "head")
        assert r.returncode == 0, r.stderr
        with engine.connect() as c:
            assert columns(c, "butler_sessions") == SESSION_COLUMNS
            assert columns(c, "butler_messages") == MESSAGE_COLUMNS
    finally:
        assert alembic_cli("upgrade", "head").returncode == 0


def test_alembic_check_无漂移(alembic_cli):
    """ORM metadata 与迁移建出来的结构必须一致（compare_type=True）。"""
    r = alembic_cli("check")
    assert r.returncode == 0, f"检测到漂移：\n{r.stdout}\n{r.stderr}"
    assert re.search(r"No new upgrade operations", r.stdout + r.stderr), r.stdout


def test_current_版本号(alembic_cli):
    r = alembic_cli("current")
    assert r.returncode == 0
    assert "20261126_01" in (r.stdout + r.stderr)


# ------------------------------------------------------------------ 结构与约束

def test_两张表都存在(engine):
    with engine.connect() as c:
        rows = c.exec_driver_sql(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name IN "
            "('butler_sessions','butler_messages') ORDER BY table_name"
        ).fetchall()
    assert [r[0] for r in rows] == ["butler_messages", "butler_sessions"]


def test_统一七字段齐全(engine):
    with engine.connect() as c:
        for table in TABLES:
            assert UNIFIED <= columns(c, table), f"{table} 缺少统一字段"


def test_字段类型符合约定(engine):
    with engine.connect() as c:
        rows = c.exec_driver_sql(
            "SELECT table_name, column_name, data_type, character_maximum_length "
            "FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name IN "
            "('butler_sessions','butler_messages')"
        ).fetchall()
    types = {(t, col): (dt, ln) for t, col, dt, ln in rows}
    assert types[("butler_sessions", "id")][0] == "uuid"
    assert types[("butler_messages", "id")][0] == "uuid"
    assert types[("butler_sessions", "entry_context")][0] == "jsonb"
    assert types[("butler_messages", "citations")][0] == "jsonb"
    assert types[("butler_sessions", "status")] == ("character varying", 16)
    assert types[("butler_sessions", "entry_page")] == ("character varying", 255)
    assert types[("butler_messages", "content")][0] == "text"
    assert types[("butler_messages", "visible_to_member")][0] == "boolean"
    assert types[("butler_messages", "reviewed_at")][0].startswith("timestamp")
    assert types[("butler_sessions", "last_message_at")][0].startswith("timestamp")


def test_九个CHECK约束都存在(engine):
    with engine.connect() as c:
        rows = c.exec_driver_sql(
            "SELECT conname FROM pg_constraint "
            "WHERE connamespace = current_schema()::regnamespace AND contype = 'c'"
        ).fetchall()
    got = {r[0] for r in rows}
    missing = CHECKS - got
    assert not missing, "缺少 CHECK 约束：%s" % sorted(missing)


def test_四个索引都存在(engine):
    with engine.connect() as c:
        rows = c.exec_driver_sql(
            "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()"
        ).fetchall()
    got = {r[0] for r in rows}
    missing = INDEXES - got
    assert not missing, "缺少索引：%s" % sorted(missing)


def test_会员active会话用部分唯一索引(engine):
    """同一会员同时只能有 1 个 active 会话，且软删除的不占位。"""
    with engine.connect() as c:
        ddl = c.exec_driver_sql(
            "SELECT indexdef FROM pg_indexes "
            "WHERE indexname = 'uq_butler_sessions_member_active'"
        ).scalar()
    assert ddl is not None, "部分唯一索引不存在"
    upper = ddl.upper()
    assert "UNIQUE" in upper
    assert "WHERE" in upper
    # PostgreSQL 会把条件改写成 ((status)::text = 'active'::text)，所以只校验关键片段
    assert "'active'" in ddl, ddl
    assert "deleted_at IS NULL" in ddl, ddl


def test_外键级联删除(engine):
    with engine.connect() as c:
        row = c.exec_driver_sql(
            "SELECT confdeltype FROM pg_constraint "
            "WHERE conname = 'fk_butler_messages_session'"
        ).first()
    assert row is not None, "缺少 fk_butler_messages_session"
    assert row[0] == "c", "外键删除动作应为 CASCADE"


# ------------------------------------------------------------------ DDL 单一来源

def test_迁移读取schema目录而不是内联SQL():
    """把 DDL 放在 schema/*.sql 里，迁移只负责读取 —— 防止三处漂移。"""
    mig = (ROOT / "alembic" / "versions" / "20261126_01_butler_chat.py").read_text(
        encoding="utf-8"
    )
    assert "_SCHEMA" in mig and "read_text" in mig
    assert "CREATE TABLE" not in mig.upper(), "迁移里不应内联 CREATE TABLE"
    for name in ("butler_sessions.sql", "butler_messages.sql"):
        assert (ROOT / "schema" / name).exists()


def test_枚举取值在SQL与模型间一致():
    """schema/*.sql 里的 IN 列表必须与 app/enums.py 完全一致。"""
    from app.enums import MessageRole, ReviewStatus, SessionStatus, SourceType

    pairs = [
        ("butler_sessions.sql", SessionStatus.values()),
        ("butler_messages.sql", MessageRole.values()),
        ("butler_messages.sql", SourceType.values()),
        ("butler_messages.sql", ReviewStatus.values()),
    ]
    for fname, values in pairs:
        sql = (ROOT / "schema" / fname).read_text(encoding="utf-8")
        for v in values:
            assert "'%s'" % v in sql, "%s 缺少枚举取值 %s" % (fname, v)
