"""FastAPI 请求体模型（Pydantic）。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChatGenerateRequest(BaseModel):
    """POST /api/chat/generate 的请求体。"""

    requirement: str = ""  # 用户原始需求；有附件时可以为空
    conversation_id: str = ""  # 会话编号（为空则服务端生成）
    title: str = ""  # 会话标题（前端自定义或自动命名；为空则后端按需求截取）
    attachment_ids: list[str] = Field(default_factory=list)  # 已上传附件 ID，正文由服务端读取


class ChatReviewRequest(BaseModel):
    """POST /api/chat/review 的请求体。"""

    code: str = ""  # 待审核代码；有代码附件时可以为空
    test_code: str = ""  # 可选：配套测试代码
    context: str = ""  # 可选：需求上下文
    conversation_id: str = ""  # 会话编号（为空则服务端生成）
    title: str = ""  # 会话标题（为空则后端默认“代码审核”）
    attachment_ids: list[str] = Field(default_factory=list)  # 已上传的代码/文档附件 ID


class ChatAutoRequest(BaseModel):
    """POST /api/chat/auto 的请求体（对话式入口：聊天 / 代码生成 / 代码审核）。

    scope：对话入口所在模式：
    - all（默认）：聊天 / 生成 / 审核三意图全部自动分流；
    - generate：代码生成模式，聊天与代码需求自动识别；
    - review：只审核模式，聊天与代码审核自动识别，不生成代码。
    """

    requirement: str = ""  # 用户输入：普通聊天内容、代码需求或待审核代码
    test_code: str = ""  # 仅审核模式：可选配套测试代码
    scope: str = "all"  # 作用域：all / generate / review
    conversation_id: str = ""  # 会话编号（为空则服务端生成）
    title: str = ""  # 会话标题（为空则后端按输入截取）
    attachment_ids: list[str] = Field(default_factory=list)  # 已上传附件 ID


class RenameRequest(BaseModel):
    """PATCH /api/conversations/{id} 的请求体。"""

    title: str  # 新标题


class CreateConversationRequest(BaseModel):
    """POST /api/conversations 的请求体：新建对话时立即持久化。"""

    conversation_id: str  # 前端生成的会话编号
    mode: str = "chat"  # 模式：chat（智能对话）/ generate / review
    title: str = ""  # 初始标题（为空则后端给默认标题）


class AnswerItem(BaseModel):
    """用户对一条澄清问题的回答。"""

    question: str = ""
    answer: str


class ChatResumeRequest(BaseModel):
    """POST /api/chat/resume 的请求体：提交补充回答并恢复被中断的执行。"""

    conversation_id: str
    thread_id: str = ""  # 中断事件返回的 thread_id
    requirement: str = ""  # 原始需求（检查点丢失时用于重新执行）
    title: str = ""
    answers: list[AnswerItem] = []


class RegisterRequest(BaseModel):
    """POST /api/auth/register 的请求体：注册并自动登录。"""

    username: str
    password: str
    display_name: str = ""
    email: str = ""


class LoginRequest(BaseModel):
    """POST /api/auth/login 的请求体。"""

    username: str
    password: str


class UpdateProfileRequest(BaseModel):
    """PATCH /api/auth/me 的请求体：更新当前用户资料（只改传入字段）。"""

    display_name: str | None = None
    email: str | None = None


class ChangePasswordRequest(BaseModel):
    """PUT /api/auth/password 的请求体：修改当前用户密码。"""

    old_password: str
    new_password: str
