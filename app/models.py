"""SQLAlchemy 2 ORM 模型：``butler_sessions`` / ``butler_messages``。

统一字段（7 个，见工单【统一技术约定】）由 :class:`BaseModel` 提供：
``id`` / ``org_id`` / ``site_id`` / ``created_at`` / ``created_by`` / ``updated_at`` / ``deleted_at``。

迁移（``alembic/versions/20261126_01_butler_chat.py``）以 ``schema/*.sql`` 为唯一 DDL 来源；
本文件只负责 ORM 映射，字段名 / 类型 / 可空性 / 默认值 / 约束名必须与 SQL 严格一致，
否则 ``alembic check`` 会报漂移。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.enums import MessageRole, ReviewStatus, SessionStatus, SourceType


def _in_clause(values: tuple[str, ...]) -> str:
    """把枚举取值拼成 CHECK 用的 IN 列表：``'active', 'closed'``。"""
    return ", ".join("'%s'" % v for v in values)


REVIEWED = ReviewStatus.reviewed()


class Base(DeclarativeBase):
    pass


class BaseModel(Base):
    """7 个统一字段。业务表一律继承它。"""

    __abstract__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ButlerSession(BaseModel):
    """一次管家对话。同一会员同时只能有 1 个 ``status='active'`` 的会话。"""

    __tablename__ = "butler_sessions"

    member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    entry_page: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="发起对话时所在页面路径，如 pages/event/detail"
    )
    entry_context: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
        comment="页面上下文，只存 event_id / resource_id 这类标识，不存页面正文",
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'active'")
    )
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handoff_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), comment="转人工后关联的交接单；本单不建该表，先留字段"
    )

    __table_args__ = (
        CheckConstraint(
            "status IN (%s)" % _in_clause(SessionStatus.values()),
            name="ck_butler_sessions_status",
        ),
        CheckConstraint(
            "jsonb_typeof(entry_context) = 'object'",
            name="ck_butler_sessions_entry_context_object",
        ),
        CheckConstraint(
            "length(btrim(entry_page)) > 0",
            name="ck_butler_sessions_entry_page_not_blank",
        ),
        # 同一会员同时只能有 1 个 active 会话（软删除的不占位）
        Index(
            "uq_butler_sessions_member_active",
            "member_id",
            unique=True,
            postgresql_where=text("status = 'active' AND deleted_at IS NULL"),
        ),
        Index("ix_butler_sessions_member_created", "member_id", "created_at"),
        {"comment": "管家对话会话：同一会员同时只能有 1 个 active 会话"},
    )


class ButlerMessage(BaseModel):
    """一条对话消息。AI 草稿未复核时不得对会员可见（由 CHECK 在库层面强制）。"""

    __tablename__ = "butler_messages"

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("butler_sessions.id", ondelete="CASCADE",
                   name="fk_butler_messages_session"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(
        Text, nullable=False, comment="消息正文，不超过 2000 字（char_length 计）"
    )
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    review_status: Mapped[str] = mapped_column(String(16), nullable=False)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        comment='引用的知识条目：[{"id": "...", "title": "..."}]',
    )
    visible_to_member: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    __table_args__ = (
        CheckConstraint(
            "role IN (%s)" % _in_clause(MessageRole.values()),
            name="ck_butler_messages_role",
        ),
        CheckConstraint(
            "source_type IN (%s)" % _in_clause(SourceType.values()),
            name="ck_butler_messages_source_type",
        ),
        CheckConstraint(
            "review_status IN (%s)" % _in_clause(ReviewStatus.values()),
            name="ck_butler_messages_review_status",
        ),
        CheckConstraint(
            "char_length(content) BETWEEN 1 AND 2000",
            name="ck_butler_messages_content_len",
        ),
        # 核心业务约束：ai_draft 且未通过复核时，不得对会员可见
        CheckConstraint(
            "source_type <> 'ai_draft' "
            "OR review_status IN (%s) "
            "OR visible_to_member = false" % _in_clause(REVIEWED),
            name="ck_butler_messages_ai_draft_needs_review",
        ),
        CheckConstraint(
            "jsonb_typeof(citations) = 'array'",
            name="ck_butler_messages_citations_array",
        ),
        Index("ix_butler_messages_session_created", "session_id", "created_at"),
        Index("ix_butler_messages_review_created", "review_status", "created_at"),
        {"comment": "管家对话消息：AI 草稿未复核不得对会员可见"},
    )
