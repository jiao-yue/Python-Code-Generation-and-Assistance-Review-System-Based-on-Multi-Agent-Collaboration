"""会话管理模块请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel


class RenameRequest(BaseModel):
    """PATCH /api/conversations/{id} 的请求体。"""

    title: str  # 新标题


class CreateConversationRequest(BaseModel):
    """POST /api/conversations 的请求体：新建对话时立即持久化。"""

    conversation_id: str  # 前端生成的会话编号
    mode: str = "chat"  # 模式：chat（智能对话）/ generate / review
    title: str = ""  # 初始标题（为空则后端给默认标题）