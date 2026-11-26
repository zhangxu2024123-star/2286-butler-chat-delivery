"""创建管家对话两表：butler_sessions / butler_messages

DDL 单一来源：``schema/butler_sessions.sql`` 与 ``schema/butler_messages.sql``
（迁移直接读取这两个文件，避免迁移 / 文档 / 测试三处漂移）。

Revision: 20261126_01
Create Date: 2026-11-26 09:40:00
"""

from __future__ import annotations

import pathlib

from alembic import op

revision = "20261126_01"
down_revision = None
branch_labels = None
depends_on = None

_SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "schema"
_UP = ("butler_sessions.sql", "butler_messages.sql")


def upgrade() -> None:
    for name in _UP:
        op.execute((_SCHEMA / name).read_text(encoding="utf-8"))


def downgrade() -> None:
    # 反向顺序：先删子表（有 FK），再删父表；索引随表一起删
    op.execute("DROP TABLE IF EXISTS butler_messages")
    op.execute("DROP TABLE IF EXISTS butler_sessions")
