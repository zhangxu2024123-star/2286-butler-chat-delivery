# -*- coding: utf-8 -*-
"""复现验收标准第 4 条：复核队列查询真的走索引。

用法（需要 DATABASE_URL）::

    python scripts/demo_explain.py            # 表空则先灌 6000 条样例
    python scripts/demo_explain.py --rows 20000

做的事：
1. 保证 butler_messages 有足够数据（pending 约每 50 条 1 条，共 ~2%）
2. ANALYZE
3. EXPLAIN (ANALYZE, BUFFERS) 两条查询
   - 工作台复核队列：``WHERE review_status = 'pending' ORDER BY created_at``
   - 消息拉取：``WHERE session_id = ? ORDER BY created_at``
4. 打印实际用到的索引，并在没走索引时以非 0 退出

为什么必须灌数据：空表或小表 PostgreSQL 一律 Seq Scan，看不出索引有没有用。
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import datetime, timezone

from sqlalchemy import create_engine, text


def seed_if_empty(conn, rows: int) -> None:
    n = conn.execute(text("SELECT count(*) FROM butler_messages")).scalar() or 0
    sid = conn.execute(text("SELECT id FROM butler_sessions LIMIT 1")).scalar()
    if sid is None:
        org = uuid.uuid4()
        sid = conn.execute(
            text("INSERT INTO butler_sessions (org_id, member_id, entry_page) "
                 "VALUES (CAST(:org AS uuid), CAST(:m AS uuid), 'pages/event/detail') "
                 "RETURNING id"),
            {"org": str(org), "m": str(uuid.uuid4())},
        ).scalar()
        print("已建 1 个样例会话 %s" % sid)
    if n >= rows:
        print("现有消息 %d 条，跳过灌数" % n)
        return

    org = conn.execute(
        text("SELECT org_id FROM butler_sessions WHERE id = CAST(:s AS uuid)"),
        {"s": str(sid)},
    ).scalar()
    base = datetime.now(timezone.utc)
    batch, made = [], 0
    for i in range(rows):
        pending = (i % 50 == 0)
        batch.append({
            "org": str(org), "sid": str(sid), "content": "样例消息 %d" % i,
            "sst": "ai_draft" if pending else "kb_answer",
            "rst": "pending" if pending else "not_required",
            "vis": not pending, "ts": base,
        })
        if len(batch) == 1000:
            conn.execute(_INSERT, batch)
            made += len(batch)
            batch = []
    if batch:
        conn.execute(_INSERT, batch)
        made += len(batch)
    conn.exec_driver_sql("ANALYZE butler_messages")
    print("灌入 %d 条消息（pending 约 %d 条）" % (made, made // 50))


_INSERT = text(
    "INSERT INTO butler_messages "
    "(org_id, session_id, role, content, source_type, review_status, "
    " visible_to_member, created_at) VALUES "
    "(CAST(:org AS uuid), CAST(:sid AS uuid), 'butler', :content, "
    " :sst, :rst, :vis, :ts)"
)

QUERIES = [
    ("工作台复核队列", "ix_butler_messages_review_created",
     "SELECT id, content, created_at FROM butler_messages "
     "WHERE review_status = 'pending' ORDER BY created_at LIMIT 20"),
    ("按会话拉消息", "ix_butler_messages_session_created",
     "SELECT id, content FROM butler_messages "
     "WHERE session_id = (SELECT id FROM butler_sessions LIMIT 1) "
     "ORDER BY created_at LIMIT 50"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=6000)
    args = ap.parse_args()

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("请先设置 DATABASE_URL", file=sys.stderr)
        return 2
    eng = create_engine(url, future=True)
    bad = 0
    with eng.begin() as c:
        seed_if_empty(c, args.rows)
    with eng.connect() as c:
        total = c.execute(text("SELECT count(*) FROM butler_messages")).scalar()
        pend = c.execute(
            text("SELECT count(*) FROM butler_messages WHERE review_status='pending'")
        ).scalar()
        print("总消息 %d 条，其中 pending %d 条（%.1f%%）\n" % (
            total, pend, pend * 100.0 / max(total, 1)))
        for label, want, sql in QUERIES:
            plan = c.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + sql).fetchall()
            body = "\n".join(r[0] for r in plan)
            hit = want in body
            print("=" * 78)
            print("%s → 期望索引 %s → %s" % (label, want, "命中 ✅" if hit else "未命中 ❌"))
            print("-" * 78)
            print(body)
            print()
            if not hit:
                bad += 1
    eng.dispose()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
