"""管家对话的枚举定义。

数据库里存的是 varchar，取值受 CHECK 约束限制；这里的枚举是**唯一的取值来源**，
模型、迁移、测试都从它取，避免三处各写一份字面量。

用法::

    from app.enums import ReviewStatus
    ReviewStatus.PENDING.value        # "pending"
    ReviewStatus.values()             # ('not_required', 'pending', ...)
    ReviewStatus.is_valid("pending")  # True
"""

from __future__ import annotations

from enum import Enum


class _StrEnum(str, Enum):
    """继承 str 便于直接比较和入库；``str(x)`` 返回取值本身而不是 ``ClassName.X``。"""

    def __str__(self) -> str:  # pragma: no cover - 极简
        return str(self.value)

    @classmethod
    def values(cls) -> tuple[str, ...]:
        return tuple(m.value for m in cls)

    @classmethod
    def is_valid(cls, v: str) -> bool:
        return v in cls.values()


class SessionStatus(_StrEnum):
    """会话状态。"""

    ACTIVE = "active"
    CLOSED = "closed"


class MessageRole(_StrEnum):
    """消息发送方角色。"""

    MEMBER = "member"     # 会员本人
    BUTLER = "butler"     # 管家（含 AI 代答）
    SYSTEM = "system"     # 系统提示


class SourceType(_StrEnum):
    """消息内容来源。

    - ``kb_answer``   已审核知识原文，可直接对会员可见
    - ``ai_draft``    AI 草稿，必须经复核（approved / edited）才能对会员可见
    - ``staff_reply`` 员工人工回复
    - ``system``      系统提示
    """

    KB_ANSWER = "kb_answer"
    AI_DRAFT = "ai_draft"
    STAFF_REPLY = "staff_reply"
    SYSTEM = "system"


class ReviewStatus(_StrEnum):
    """复核状态。

    ``not_required`` 无需复核；``pending`` 待复核；``approved`` 已通过；
    ``rejected`` 已驳回；``edited`` 修改后发送。

    ``ai_draft`` 只有在 ``approved`` / ``edited`` 时才允许 ``visible_to_member = true``。
    """

    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EDITED = "edited"

    @classmethod
    def reviewed(cls) -> tuple[str, ...]:
        """视为「已通过复核」的取值。"""
        return (cls.APPROVED.value, cls.EDITED.value)
