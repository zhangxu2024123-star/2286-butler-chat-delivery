"""pytest 公共夹具：真实 PostgreSQL 16 + 真实 alembic 迁移。

不 mock 数据库 —— 验收标准第 1、2、3、4 条（迁移往返、CHECK 拒绝、部分唯一索引、
索引命中）都必须在真库上验。连接串从 ``DATABASE_URL`` 读；库连不上时整组用例 skip
而不是 error。
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

URL = os.environ.get("DATABASE_URL", "").strip()


def _alembic(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(ROOT),
        env={**os.environ, "DATABASE_URL": URL},
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.fixture(scope="session")
def alembic_cli():
    return _alembic


@pytest.fixture(scope="session")
def engine():
    from sqlalchemy import create_engine

    if not URL:
        pytest.skip("未设置 DATABASE_URL")
    eng = create_engine(URL, future=True)
    try:
        with eng.connect() as c:
            c.exec_driver_sql("SELECT 1")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"DATABASE_URL 连不上：{exc}")
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def migrated(engine):
    """把库迁到最新版本；用例跑完回滚到 base，保证可重复执行。"""
    r = _alembic("upgrade", "head")
    assert r.returncode == 0, f"alembic upgrade 失败：{r.stderr}"
    yield
    _alembic("downgrade", "base")


@pytest.fixture()
def db(engine, migrated):
    """每个用例前清空两表，用例拿到一个 Session。"""
    from sqlalchemy.orm import Session

    with engine.begin() as c:
        c.exec_driver_sql("TRUNCATE butler_messages, butler_sessions CASCADE")
    with Session(engine) as session:
        yield session
        session.rollback()


# --------------------------------------------------------------- 造数辅助

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE = uuid.UUID("22222222-2222-4222-8222-222222222222")
USER = uuid.UUID("33333333-3333-4333-8333-333333333333")


def make_session(db, *, member_id: uuid.UUID | None = None, org_id: uuid.UUID = ORG,
                 status: str = "active", entry_page: str = "pages/event/detail",
                 entry_context: dict | None = None):
    """插一个会话并 flush（拿到 id），返回 ORM 对象。"""
    from app.models import ButlerSession

    row = ButlerSession(
        org_id=org_id, site_id=SITE, created_by=USER,
        member_id=member_id or uuid.uuid4(),
        entry_page=entry_page,
        entry_context={} if entry_context is None else entry_context,
        status=status,
    )
    db.add(row)
    db.flush()
    return row


def make_message(db, session, *, role: str = "butler", content: str = "虚构的管家回复内容",
                 source_type: str = "kb_answer", review_status: str = "not_required",
                 visible_to_member: bool = True, citations: list | None = None):
    """插一条消息并 flush，返回 ORM 对象。"""
    from app.models import ButlerMessage

    row = ButlerMessage(
        org_id=session.org_id, site_id=session.site_id, created_by=USER,
        session_id=session.id, role=role, content=content,
        source_type=source_type, review_status=review_status,
        visible_to_member=visible_to_member,
        citations=[] if citations is None else citations,
    )
    db.add(row)
    db.flush()
    return row


def make_ai_draft(db, session, *, review_status: str = "pending",
                  visible_to_member: bool = False):
    """AI 草稿消息的常用组合。"""
    return make_message(
        db, session, role="butler", content="（AI 草稿）这是一条待复核的自动回复",
        source_type="ai_draft", review_status=review_status,
        visible_to_member=visible_to_member,
        citations=[{"id": "kb-001", "title": "入会流程说明"}],
    )


def bulk_messages(engine, *, org_id, site_id, session_id, n: int, pending_every: int = 50):
    """灌 n 条消息用于 EXPLAIN：每 pending_every 条里有 1 条 pending，
    模拟「复核队列只占很小一部分」的真实分布。

    走独立连接批量 INSERT，调用前请确保会话行已提交。
    """
    from sqlalchemy import text as sql

    rows = []
    base = datetime.now(timezone.utc)
    for i in range(n):
        pending = (i % pending_every == 0)
        rows.append({
            "org": str(org_id), "site": str(site_id),
            "sid": str(session_id), "content": "批量样例消息 %d" % i,
            "sst": "ai_draft" if pending else "kb_answer",
            "rst": "pending" if pending else "not_required",
            "vis": (not pending),
            "ts": base,
        })
    with engine.begin() as c:
        c.execute(
            sql(
                "INSERT INTO butler_messages "
                "(org_id, site_id, session_id, role, content, source_type, "
                " review_status, visible_to_member, created_at) "
                "VALUES (CAST(:org AS uuid), CAST(:site AS uuid), "
                "        CAST(:sid AS uuid), 'butler', :content, "
                "        :sst, :rst, :vis, :ts)"
            ),
            rows,
        )
        c.exec_driver_sql("ANALYZE butler_messages")
    return n
