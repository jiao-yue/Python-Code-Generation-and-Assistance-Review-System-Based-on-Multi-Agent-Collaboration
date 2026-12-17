"""FastAPI 请求体模型（Pydantic）：按业务域拆分后统一在此导出。"""

from __future__ import annotations

from api.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    UpdateProfileRequest,
)
from api.schemas.chat import (
    AnswerItem,
    ChatAutoRequest,
    ChatGenerateRequest,
    ChatResumeRequest,
    ChatReviewRequest,
)
from api.schemas.conversations import CreateConversationRequest, RenameRequest

__all__ = [
    "AnswerItem",
    "ChangePasswordRequest",
    "ChatAutoRequest",
    "ChatGenerateRequest",
    "ChatResumeRequest",
    "ChatReviewRequest",
    "CreateConversationRequest",
    "LoginRequest",
    "RegisterRequest",
    "RenameRequest",
    "UpdateProfileRequest",
]