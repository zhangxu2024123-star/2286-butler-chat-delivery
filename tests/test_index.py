"""验收标准第 4 条：按 ``review_status=pending`` 与时间查复核队列，EXPLAIN 走索引。

为什么单独一个文件：这条要求必须在**有真实数据分布**的库上验。空表和小表
PostgreSQL 一律走 Seq Scan，只有灌够数据并 ANALYZE 之后，规划器才会真正选索引。
这里灌 6000 条、其中 pending 约占 2%，模拟「复核队列只占很小一部分」的真实情况。

真库用例（PostgreSQL 16），需要 ``DATABASE_URL``。
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy.orm import Session

from tests.conftest import bulk_messages, make_session

REVIEW_IDX = "ix_butler_messages_review_created"
SESSION_IDX = "ix_butler_messages_session_created"
N_ROWS = 6000


def _plan(conn, sql: str) -> tuple[str, dict]:
    """取 EXPLAIN (FORMAT JSON) 的计划文本与原始结构。

    注意用 exec_driver_sql 时参数占位符是 driver 风格（psycopg 用 %s），
    SQLAlchemy 的 ``:name`` 不会生效；这里的 SQL 都是测试内拼好的常量，无需绑定。
    """
    row = conn.exec_driver_sql("EXPLAIN (FORMAT JSON) " + sql).scalar()
    plan = row if isinstance(row, list) else json.loads(row)
    return json.dumps(plan, ensure_ascii=False), plan[0]["Plan"]


def _indexes_in(node, out=None) -> set[str]:
    """递归收集计划树里用到的索引名。"""
    out = set() if out is None else out
    if isinstance(node, dict):
        if node.get("Index Name"):
            out.add(node["Index Name"])
        for v in node.values():
            _indexes_in(v, out)
    elif isinstance(node, list):
        for v in node:
            _indexes_in(v, out)
    return out


@pytest.fixture(scope="module")
def seeded(engine, migrated):
    """建一个会话 + 灌 6000 条消息（pending 每 50 条一条）。"""
    with engine.begin() as c:
        c.exec_driver_sql("TRUNCATE butler_messages, butler_sessions CASCADE")
    with Session(engine) as db:
        s = make_session(db)
        db.commit()
        org, site, sid = s.org_id, s.site_id, s.id
    bulk_messages(engine, org_id=org, site_id=site, session_id=sid, n=N_ROWS)
    return {"org": str(org), "site": str(site), "sid": str(sid)}


def test_复核队列查询命中review索引(engine, seeded):
    """验收标准第 4 条：WHERE review_status='pending' ORDER BY created_at。"""
    sql = ("SELECT id, content FROM butler_messages "
           "WHERE review_status = 'pending' ORDER BY created_at LIMIT 20")
    with engine.connect() as c:
        text, plan = _plan(c, sql)
        used = _indexes_in(plan)
    assert REVIEW_IDX in used, (
        "复核队列查询未命中 %s，实际用到的索引：%s\n计划：\n%s"
        % (REVIEW_IDX, sorted(used) or "（无，走了 Seq Scan）", text)
    )


def test_复核队列查询用索引扫描而非全表(engine, seeded):
    """除了命中索引，还要确认不是 Seq Scan 兜底（否则等于没建）。"""
    sql = ("SELECT id FROM butler_messages WHERE review_status = 'pending' "
           "AND created_at > now() - interval '30 days' "
           "ORDER BY created_at LIMIT 20")
    with engine.connect() as c:
        text, plan = _plan(c, sql)
        used = _indexes_in(plan)
    assert REVIEW_IDX in used, "计划：\n%s\n用到：%s" % (text, sorted(used))
    assert plan.get("Node Type") != "Seq Scan", text


def test_按会话拉消息命中session索引(engine, seeded):
    """第二个索引：(session_id, created_at) 支撑消息拉取。"""
    sql = ("SELECT id FROM butler_messages WHERE session_id = '%s'::uuid "
           "ORDER BY created_at LIMIT 50") % seeded["sid"]
    with engine.connect() as c:
        text, plan = _plan(c, sql)
        used = _indexes_in(plan)
    assert SESSION_IDX in used, (
        "消息拉取未命中 %s，实际：%s\n计划：\n%s"
        % (SESSION_IDX, sorted(used) or "（无）", text)
    )


def test_pending实际条数与预期一致(engine, seeded):
    """数据分布自检：确认 pending 占比确实是约 2%，否则上面两条测试没有意义。"""
    with engine.connect() as c:
        total = c.exec_driver_sql("SELECT count(*) FROM butler_messages").scalar()
        pend = c.exec_driver_sql(
            "SELECT count(*) FROM butler_messages WHERE review_status = 'pending'"
        ).scalar()
    assert total >= N_ROWS
    assert 0 < pend < total * 0.1, "pending 占比应远小于全表（实际 %d/%d）" % (pend, total)
