"""验收标准第 2、3 条 + 约束层面的边界。

覆盖：
- 验收 2：``ai_draft + pending + visible_to_member=true`` 被 CHECK 拒绝
- 验收 3：同一会员插入第二个 ``active`` 会话失败
- 其余：内容长度、枚举取值、JSONB 形态、FK 级联、默认值

真库用例（PostgreSQL 16），需要 ``DATABASE_URL``。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import ButlerMessage, ButlerSession
from tests.conftest import ORG, make_ai_draft, make_message, make_session


# ------------------------------------------------------- 验收标准第 2 条

def test_ai草稿待复核且对会员可见被拒绝(db):
    """验收标准第 2 条：ai_draft + pending + visible_to_member=true 必须被拒。"""
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(
            db, session, role="butler", content="（AI 草稿）未复核就发给会员",
            source_type="ai_draft", review_status="pending", visible_to_member=True,
        )
    assert "ck_butler_messages_ai_draft_needs_review" in str(ei.value)


def test_ai草稿被驳回但仍对会员可见被拒绝(db):
    """rejected 也不属「已通过复核」，同样不许可见。"""
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(
            db, session, role="butler", content="（AI 草稿）已驳回",
            source_type="ai_draft", review_status="rejected", visible_to_member=True,
        )
    assert "ck_butler_messages_ai_draft_needs_review" in str(ei.value)


def test_ai草稿待复核但对会员不可见可以写入(db):
    """正常路径：草稿待在复核队列里，会员看不到。"""
    session = make_session(db)
    row = make_ai_draft(db, session, review_status="pending", visible_to_member=False)
    assert db.get(ButlerMessage, row.id).visible_to_member is False


def test_ai草稿复核通过后可以对会员可见(db):
    session = make_session(db)
    row = make_ai_draft(db, session, review_status="approved", visible_to_member=True)
    assert db.get(ButlerMessage, row.id).visible_to_member is True


def test_ai草稿修改后发送可以对会员可见(db):
    """edited（修改后发送）等同已通过复核。"""
    session = make_session(db)
    row = make_ai_draft(db, session, review_status="edited", visible_to_member=True)
    assert db.get(ButlerMessage, row.id).visible_to_member is True


def test_已审核知识原文可以直接对会员可见(db):
    """非 ai_draft 来源不受该 CHECK 限制。"""
    session = make_session(db)
    row = make_message(db, session, source_type="kb_answer",
                       review_status="not_required", visible_to_member=True)
    assert db.get(ButlerMessage, row.id).visible_to_member is True


def test_员工回复可以直接对会员可见(db):
    session = make_session(db)
    row = make_message(db, session, source_type="staff_reply",
                       review_status="not_required", visible_to_member=True)
    assert db.get(ButlerMessage, row.id).visible_to_member is True


def test_草稿先不可见复核通过后改为可见(db):
    """状态流转：入库不可见 → 复核通过 → 改可见，两步都合法。"""
    session = make_session(db)
    row = make_ai_draft(db, session, review_status="pending", visible_to_member=False)
    row.review_status = "approved"
    row.visible_to_member = True
    row.reviewed_by = uuid.uuid4()
    row.reviewed_at = datetime.now(timezone.utc)
    db.flush()
    got = db.get(ButlerMessage, row.id)
    assert got.review_status == "approved" and got.visible_to_member is True


# ------------------------------------------------------- 验收标准第 3 条

def test_同一会员第二个active会话失败(db):
    """验收标准第 3 条：部分唯一索引 uq_butler_sessions_member_active。"""
    member = uuid.uuid4()
    make_session(db, member_id=member, status="active")
    with pytest.raises(IntegrityError) as ei:
        make_session(db, member_id=member, status="active")
    assert "uq_butler_sessions_member_active" in str(ei.value)


def test_会话关闭后可以开新的(db):
    member = uuid.uuid4()
    first = make_session(db, member_id=member, status="active")
    first.status = "closed"
    db.flush()
    again = make_session(db, member_id=member, status="active")
    assert again.id != first.id


def test_软删的active会话不占位(db):
    member = uuid.uuid4()
    first = make_session(db, member_id=member, status="active")
    first.deleted_at = datetime.now(timezone.utc)
    db.flush()
    again = make_session(db, member_id=member, status="active")
    assert again.id != first.id


def test_不同会员可以各自有active会话(db):
    make_session(db, member_id=uuid.uuid4(), status="active")
    make_session(db, member_id=uuid.uuid4(), status="active")
    n = db.scalar(select(ButlerSession.id).limit(1))
    assert n is not None


def test_同一会员可以有多个已关闭会话(db):
    member = uuid.uuid4()
    make_session(db, member_id=member, status="closed")
    make_session(db, member_id=member, status="closed")
    n = len(db.scalars(
        select(ButlerSession).where(ButlerSession.member_id == member)
    ).all())
    assert n == 2


# ------------------------------------------------------- 枚举与格式

def test_会话状态只能是两种(db):
    with pytest.raises(IntegrityError) as ei:
        make_session(db, status="archived")
    assert "ck_butler_sessions_status" in str(ei.value)


def test_消息角色只能是三种(db):
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(db, session, role="robot")
    assert "ck_butler_messages_role" in str(ei.value)


def test_来源类型只能是四种(db):
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(db, session, source_type="human")
    assert "ck_butler_messages_source_type" in str(ei.value)


def test_复核状态只能是五种(db):
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(db, session, source_type="kb_answer", review_status="done")
    assert "ck_butler_messages_review_status" in str(ei.value)


def test_正文超过2000字被拒绝(db):
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(db, session, content="字" * 2001)
    assert "ck_butler_messages_content_len" in str(ei.value)


def test_正文正好2000字可以写入(db):
    session = make_session(db)
    row = make_message(db, session, content="字" * 2000)
    assert len(db.get(ButlerMessage, row.id).content) == 2000


def test_正文为空被拒绝(db):
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(db, session, content="")
    assert "ck_butler_messages_content_len" in str(ei.value)


def test_entry_page不能为空串(db):
    with pytest.raises(IntegrityError) as ei:
        make_session(db, entry_page="   ")
    assert "ck_butler_sessions_entry_page_not_blank" in str(ei.value)


def test_entry_context必须是对象(db):
    with pytest.raises(IntegrityError) as ei:
        make_session(db, entry_context=["event_id"])
    assert "ck_butler_sessions_entry_context_object" in str(ei.value)


def test_citations必须是数组(db):
    session = make_session(db)
    with pytest.raises(IntegrityError) as ei:
        make_message(db, session, citations={"id": "kb-001"})
    assert "ck_butler_messages_citations_array" in str(ei.value)


# ------------------------------------------------------- FK 与默认值

def test_消息必须挂到存在的会话上(db):
    with pytest.raises(IntegrityError) as ei:
        db.add(ButlerMessage(
            org_id=ORG, session_id=uuid.uuid4(), role="butler",
            content="孤儿消息", source_type="system", review_status="not_required",
            visible_to_member=False, citations=[],
        ))
        db.flush()
    assert "fk_butler_messages_session" in str(ei.value)


def test_删除会话级联删除消息(db):
    session = make_session(db)
    make_message(db, session)
    db.delete(session)
    db.flush()
    assert db.scalar(
        select(ButlerMessage.id).where(ButlerMessage.session_id == session.id)
    ) is None


def test_统一字段默认值生效(db):
    """id / created_at / updated_at 由数据库默认值生成，应用层不传也能落库。"""
    session = make_session(db)
    db.flush()
    assert session.id is not None
    assert session.created_at is not None
    assert session.updated_at is not None
    assert session.status == "active"
    assert session.entry_context == {}


def test_消息默认不可见且引用为空数组(db):
    """visible_to_member 默认 false、citations 默认 []，避免应用层漏传。"""
    session = make_session(db)
    db.execute(
        text("INSERT INTO butler_messages (org_id, session_id, role, content, "
             "source_type, review_status) VALUES "
             "(CAST(:org AS uuid), CAST(:sid AS uuid), 'system', '系统提示', "
             " 'system', 'not_required')"),
        {"org": str(session.org_id), "sid": str(session.id)},
    )
    got = db.scalar(
        select(ButlerMessage).where(ButlerMessage.session_id == session.id)
    )
    assert got.visible_to_member is False
    assert got.citations == []


def test_JSONB_上下文与引用可查询(db):
    session = make_session(db, entry_context={"event_id": "evt-001", "resource_id": "res-9"})
    make_ai_draft(db, session, review_status="approved", visible_to_member=True)
    ctx = db.scalar(
        select(ButlerSession.entry_context).where(ButlerSession.id == session.id)
    )
    cits = db.scalar(
        select(ButlerMessage.citations).where(ButlerMessage.session_id == session.id)
    )
    assert ctx["event_id"] == "evt-001"
    assert cits[0]["id"] == "kb-001"
