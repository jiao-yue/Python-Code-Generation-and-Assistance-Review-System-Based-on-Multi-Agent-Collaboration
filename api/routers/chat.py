"""对话与代码生成/审核路由：统一以 SSE 流式返回生成、审核、恢复结果。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from api.deps import CurrentUser
from api.schemas.chat import (
    ChatAutoRequest,
    ChatGenerateRequest,
    ChatResumeRequest,
    ChatReviewRequest,
)
from api.streaming import (
    _generation_input,
    _get_attachments,
    _next_turn_no,
    _recent_chat_history,
    _review_input,
    chat_event_stream,
)
from config import settings
from graph.chat_graph import has_pending_clarification, new_thread_id
from services.chat.chat_memory import chat_memory

router = APIRouter(prefix="/chat", tags=["对话"])


def _new_conversation_id() -> str:
    """生成会话编号；测试模式下加 test_ 前缀，便于测试结束自动清理。"""
    prefix = "test_" if settings.TEST_MODE else "c_"
    return f"{prefix}{uuid.uuid4().hex[:12]}"


def _ensure_conversation_access(conversation_id: str, user_id: int) -> None:
    """校验会话归属：不存在可继续（稍后新建）；属于其他用户时按不存在处理。"""
    meta = chat_memory.get_conversation_meta(conversation_id)
    if meta is not None and meta.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")


@router.post("/generate")
def chat_generate(req: ChatGenerateRequest, current_user: CurrentUser) -> StreamingResponse:
    """生成模式（SSE）：需求正文和附件材料一起进入确认、生成、审核与测试。"""
    attachments = _get_attachments(req.attachment_ids)
    requirement = _generation_input(req.requirement, attachments)
    if not requirement.strip():
        raise HTTPException(status_code=400, detail="需求或附件不能为空")
    user_id = int(current_user["id"])
    conversation_id = req.conversation_id or _new_conversation_id()
    _ensure_conversation_access(conversation_id, user_id)
    fallback_title = req.requirement.strip()[:18]
    if not fallback_title and attachments:
        fallback_title = attachments[0].filename[:18]
    title = req.title.strip() or fallback_title or "附件代码生成"
    return StreamingResponse(
        chat_event_stream(
            mode="generate",
            conversation_id=conversation_id,
            raw_requirement=requirement,
            pasted_code="",
            pasted_test="",
            persist_title=title,
            thread_id=new_thread_id(conversation_id),
            user_id=user_id,
        ),
        media_type="text/event-stream",
    )


@router.post("/review")
def chat_review(req: ChatReviewRequest, current_user: CurrentUser) -> StreamingResponse:
    """仅审核模式（SSE）：粘贴代码与代码附件可单独或共同参与审核。"""
    attachments = _get_attachments(req.attachment_ids)
    code = _review_input(req.code, attachments)
    if not code.strip():
        raise HTTPException(status_code=400, detail="待审核代码或代码附件不能为空")
    user_id = int(current_user["id"])
    conversation_id = req.conversation_id or _new_conversation_id()
    _ensure_conversation_access(conversation_id, user_id)
    requirement = req.context or "请审核以下代码的质量、安全与逻辑。"
    # 优先用前端标题，否则默认“代码审核”
    review_title = req.title.strip() or "代码审核"
    return StreamingResponse(
        chat_event_stream(
            mode="review",
            conversation_id=conversation_id,
            raw_requirement=requirement,
            pasted_code=code,
            pasted_test=req.test_code,
            persist_title=review_title,
            thread_id=new_thread_id(conversation_id),
            user_id=user_id,
        ),
        media_type="text/event-stream",
    )


@router.post("/auto")
def chat_auto(req: ChatAutoRequest, current_user: CurrentUser) -> StreamingResponse:
    """对话式入口（SSE）：自动分辨普通聊天、代码生成与代码审核需求。

    代码生成与只审核两个模式共用该入口：scope=generate 时聊天、生成、审核
    自动分流；scope=review 时只做聊天或代码审核，不生成代码。
    """
    attachments = _get_attachments(req.attachment_ids)
    content = _generation_input(req.requirement, attachments)
    if not content.strip():
        raise HTTPException(status_code=400, detail="输入内容或附件不能为空")
    user_id = int(current_user["id"])
    scope = req.scope if req.scope in ("all", "generate", "review") else "all"
    test_code = req.test_code if scope == "review" else ""
    conversation_id = req.conversation_id or _new_conversation_id()
    _ensure_conversation_access(conversation_id, user_id)
    fallback_title = req.requirement.strip()[:18]
    if not fallback_title and attachments:
        fallback_title = attachments[0].filename[:18]
    title = (
        req.title.strip()
        or fallback_title
        or ("代码审核" if scope == "review" else "新的对话")
    )
    # 普通聊天支持多轮上下文：读取该会话最近的对话记录一并送入模型
    history = _recent_chat_history(conversation_id, user_id=user_id)
    persist_mode = "review" if scope == "review" else (
        "generate" if scope == "generate" else "chat"
    )
    return StreamingResponse(
        chat_event_stream(
            mode="chat",
            conversation_id=conversation_id,
            raw_requirement=content,
            pasted_code="",
            pasted_test=test_code,
            persist_title=title,
            thread_id=new_thread_id(conversation_id),
            chat_history=history,
            scope=scope,
            persist_mode=persist_mode,
            user_id=user_id,
        ),
        media_type="text/event-stream",
    )


@router.post("/resume")
def chat_resume(req: ChatResumeRequest, current_user: CurrentUser) -> StreamingResponse:
    """提交需求澄清回答，恢复此前被中断的生成流程（SSE 流式）。"""
    answers = [item for item in req.answers if item.answer.strip()]
    if not answers:
        raise HTTPException(status_code=400, detail="补充回答不能为空")
    user_id = int(current_user["id"])
    conversation = chat_memory.get_conversation(req.conversation_id, user_id=user_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="会话不存在或数据库不可用")

    # 优先使用持久化的原始需求：其中可能包含附件正文，服务重启后的恢复不能丢附件。
    stored_requirement = next(
        (
            message.get("text", "")
            for message in conversation["messages"]
            if message.get("role") == "user" and message.get("kind") == "text"
        ),
        "",
    )
    requirement = stored_requirement or req.requirement.strip() or "按已确认需求继续"
    title = req.title.strip() or conversation["title"]
    answer_text = "；".join(
        f"{item.question.strip()}：{item.answer.strip()}"
        if item.question.strip()
        else item.answer.strip()
        for item in answers
    )
    chat_memory.save_answer(req.conversation_id, answer_text, _next_turn_no(req.conversation_id))
    payload = [
        {"question": item.question.strip(), "answer": item.answer.strip()} for item in answers
    ]

    if req.thread_id and has_pending_clarification(req.thread_id):
        # 正常恢复：从断点继续，不重复写入用户原始需求
        return StreamingResponse(
            chat_event_stream(
                mode="generate",
                conversation_id=req.conversation_id,
                raw_requirement=requirement,
                pasted_code="",
                pasted_test="",
                persist_title=title,
                thread_id=req.thread_id,
                answers=payload,
                skip_interrupt=True,
                result_only=True,
                user_id=user_id,
            ),
            media_type="text/event-stream",
        )

    # 检查点丢失（如服务重启）：把回答并入需求后重新执行，并跳过再次中断
    merged_requirement = f"{requirement}\n\n补充说明：\n" + "\n".join(
        f"- {item.question.strip()}：{item.answer.strip()}"
        if item.question.strip()
        else f"- {item.answer.strip()}"
        for item in answers
    )
    return StreamingResponse(
        chat_event_stream(
            mode="generate",
            conversation_id=req.conversation_id,
            raw_requirement=merged_requirement,
            pasted_code="",
            pasted_test="",
            persist_title=title,
            skip_interrupt=True,
            result_only=True,
            user_id=user_id,
        ),
        media_type="text/event-stream",
    )


__all__ = ["router", "chat_generate", "chat_review", "chat_auto", "chat_resume"]