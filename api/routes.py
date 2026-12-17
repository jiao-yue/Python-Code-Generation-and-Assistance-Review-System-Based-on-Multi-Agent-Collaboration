"""FastAPI 路由：健康检查、会话管理、附件上传与聊天 SSE 接口。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from api.auth import get_current_user
from api.schemas import (
    ChatAutoRequest,
    ChatGenerateRequest,
    ChatResumeRequest,
    ChatReviewRequest,
    CreateConversationRequest,
    RenameRequest,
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
from services.export.export_service import (
    ExportError,
    ExportTooLarge,
    build_conversation_export,
)
from services.files.document_parser import UploadError
from services.files.upload_service import upload_service
from services.rag.rag_retriever import rag_retriever

router = APIRouter()

# 索引刷新失败后，即使用户重传的是重复附件，也必须允许再次尝试刷新。
_knowledge_refresh_pending = False


def _new_conversation_id() -> str:
    """生成会话编号；测试模式下加 test_ 前缀，便于测试结束自动清理。"""
    prefix = "test_" if settings.TEST_MODE else "c_"
    return f"{prefix}{uuid.uuid4().hex[:12]}"


def _ensure_conversation_access(conversation_id: str, user_id: int) -> None:
    """校验会话归属：不存在可继续（稍后新建）；属于其他用户时按不存在处理。"""
    meta = chat_memory.get_conversation_meta(conversation_id)
    if meta is not None and meta.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="会话不存在或无权访问")


@router.get("/api/health")
def health() -> dict[str, Any]:
    """健康检查：返回模型提供方、模型名、运行模式、持久记忆与知识库状态。"""
    provider, _api_key, _base, model = settings.resolve_llm_provider()
    configured_provider = (settings.LLM_PROVIDER or "").strip().lower() or "deepseek"
    is_local = provider == "ollama"
    # 云端配置缺失时已自动回退本地 Ollama；mock 只在 FORCE_MOCK 或显式 mock 时出现。
    mode = "mock" if provider == "mock" else ("local" if is_local else "api")
    # 首次调用时确保向量索引已建好，让前端能展示“知识库 N 条”
    rag_available = rag_retriever.ensure_index()
    rag_stats = rag_retriever.stats()
    rag_stats["available"] = rag_available
    return {
        "status": "ok",
        "provider": provider,
        "configured_provider": configured_provider,
        "fallback_to_ollama": bool(is_local and configured_provider != "ollama"),
        "model": model,
        "mode": mode,
        "test_mode": settings.TEST_MODE,
        "max_rounds": settings.MAX_ROUNDS,
        "memory": "mysql" if chat_memory.available else "unavailable",
        "rag": rag_stats,
    }


@router.get("/api/conversations")
def list_conversations(
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """返回当前登录用户的持久化会话列表（按更新时间倒序）。"""
    return {
        "conversations": chat_memory.list_conversations(user_id=int(current_user["id"]))
    }


@router.post("/api/conversations")
def create_conversation(
    req: CreateConversationRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """新建对话时立即落库，归属当前用户；刷新或重开浏览器后对话不消失。"""
    if not req.conversation_id.strip():
        raise HTTPException(status_code=400, detail="会话编号不能为空")
    mode = req.mode if req.mode in ("chat", "generate", "review") else "chat"
    default_title = {
        "review": "新的代码审核",
        "generate": "新的代码生成",
        "chat": "新的对话",
    }[mode]
    title = req.title.strip() or default_title
    if len(title) > 255:
        raise HTTPException(status_code=400, detail="标题过长（最多 255 字）")
    if not chat_memory.available:
        raise HTTPException(status_code=503, detail="数据库不可用，无法创建会话")
    user_id = int(current_user["id"])
    meta = chat_memory.get_conversation_meta(req.conversation_id)
    if meta is not None and meta.get("user_id") != user_id:
        raise HTTPException(status_code=409, detail="会话编号已存在，请更换后重试")
    chat_memory.create_conversation(
        req.conversation_id, mode, title, user_id=user_id
    )
    return {"status": "created", "id": req.conversation_id, "mode": mode, "title": title}


@router.get("/api/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """返回当前用户的单个会话；不存在或不属于本人时返回 404。"""
    conversation = chat_memory.get_conversation(
        conversation_id, user_id=int(current_user["id"])
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="会话不存在或数据库不可用")
    return conversation


@router.get("/api/conversations/{conversation_id}/export")
def export_conversation(
    conversation_id: str,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
    format: str = "zip",
    scope: str = "latest",
) -> Response:
    """导出当前用户的会话结果。

    - format=zip：返回 ZIP，内含需求、各轮代码/测试/审核报告/pytest 结果；
    - scope=latest：只导出最后一次结果；scope=all：导出所有轮次结果。
    """
    if format.lower() != "zip":
        raise HTTPException(status_code=400, detail="当前仅支持 format=zip")
    if scope not in ("latest", "all"):
        raise HTTPException(status_code=400, detail="scope 只能是 latest 或 all")
    conversation = chat_memory.get_conversation(
        conversation_id, user_id=int(current_user["id"])
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="会话不存在或数据库不可用")
    try:
        payload = build_conversation_export(conversation, scope=scope)
    except ExportTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ExportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    filename = f"conversation_{conversation_id[:12]}_{datetime.now():%Y%m%d_%H%M%S}.zip"
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.patch("/api/conversations/{conversation_id}")
def rename_conversation(
    conversation_id: str,
    req: RenameRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """重命名当前用户的会话；标题为空返回 400，不存在返回 404。"""
    title = req.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="标题不能为空")
    if len(title) > 255:
        raise HTTPException(status_code=400, detail="标题过长（最多 255 字）")
    if not chat_memory.available:
        raise HTTPException(status_code=503, detail="数据库不可用，无法重命名")
    updated = chat_memory.rename_conversation(
        conversation_id, title, user_id=int(current_user["id"])
    )
    if not updated:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"status": "renamed", "id": conversation_id, "title": title}


@router.delete("/api/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """删除当前用户的会话及其全部消息；不存在的会话保持幂等成功。"""
    if not chat_memory.available:
        raise HTTPException(status_code=503, detail="数据库不可用，无法删除")
    user_id = int(current_user["id"])
    deleted = chat_memory.delete_conversation(conversation_id, user_id=user_id)
    if not deleted and chat_memory.get_conversation_meta(conversation_id) is not None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"status": "deleted", "id": conversation_id}


@router.post("/api/uploads")
async def upload_attachments(
    files: Annotated[list[UploadFile], File()],
    _current_user: Annotated[dict[str, Any], Depends(get_current_user)],
    import_to_knowledge: Annotated[bool, Form()] = False,
) -> dict[str, Any]:
    """上传并解析附件；相同 MD5 复用记录，入库后统一刷新一次 RAG。

    多文件上传采用逐文件结果：某一个文件格式错误不会撤销其他成功文件。
    图片和扫描 PDF 的 OCR 在线程池中执行，避免阻塞 FastAPI 事件循环。
    """
    global _knowledge_refresh_pending
    if len(files) > settings.UPLOAD_MAX_FILES:
        raise HTTPException(
            status_code=413, detail=f"一次最多上传 {settings.UPLOAD_MAX_FILES} 个文件"
        )

    results: list[dict[str, Any]] = []
    refresh_needed = False
    for upload in files:
        filename = upload.filename or "未命名附件"
        try:
            data = await upload.read(settings.UPLOAD_MAX_FILE_BYTES + 1)
            if len(data) > settings.UPLOAD_MAX_FILE_BYTES:
                raise UploadError(
                    f"单个文件不能超过 {settings.UPLOAD_MAX_FILE_BYTES // (1024 * 1024)} MB"
                )
            outcome = await run_in_threadpool(
                upload_service.save_upload, filename, data, import_to_knowledge
            )
            if import_to_knowledge and outcome.record.get("in_knowledge"):
                refresh_needed = (
                    refresh_needed or outcome.knowledge_changed or _knowledge_refresh_pending
                )
            if import_to_knowledge and outcome.knowledge_changed:
                message = (
                    "MD5 重复，复用附件并已导入知识库"
                    if outcome.duplicate
                    else "已上传并导入知识库"
                )
            elif import_to_knowledge:
                message = "MD5 重复，知识库中已存在，已跳过"
            elif outcome.duplicate:
                message = "MD5 重复，已复用原附件"
            else:
                message = "附件已上传"
            results.append(
                {
                    "status": "duplicate" if outcome.duplicate else "uploaded",
                    "message": message,
                    "knowledge_changed": outcome.knowledge_changed,
                    "attachment": outcome.record,
                }
            )
        except UploadError as exc:
            results.append({"status": "error", "filename": filename, "message": str(exc)})
        except Exception as exc:
            print(f"[Upload] {filename} 处理失败：{type(exc).__name__}: {exc}")
            results.append(
                {
                    "status": "error",
                    "filename": filename,
                    "message": f"附件处理失败：{type(exc).__name__}",
                }
            )
        finally:
            await upload.close()

    index_refreshed: bool | None = None
    if refresh_needed:
        index_refreshed = await run_in_threadpool(rag_retriever.refresh)
        _knowledge_refresh_pending = not index_refreshed
        if not index_refreshed:
            for result in results:
                if result.get("knowledge_changed"):
                    result["message"] += "；资料已保存，但索引刷新失败，可稍后重试"
    return {
        "results": results,
        "index_refreshed": index_refreshed,
        "knowledge_chunks": rag_retriever.chunk_count if index_refreshed else None,
    }


@router.get("/api/knowledge/documents")
def list_knowledge_documents(
    _current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """列出已导入 RAG 的上传附件；内置 Markdown 不在此重复展示。"""
    try:
        documents = upload_service.list_records(knowledge_only=True)
    except UploadError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"documents": documents, "total": len(documents)}


@router.post("/api/chat/generate")
def chat_generate(
    req: ChatGenerateRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> StreamingResponse:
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


@router.post("/api/chat/review")
def chat_review(
    req: ChatReviewRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> StreamingResponse:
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


@router.post("/api/chat/auto")
def chat_auto(
    req: ChatAutoRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> StreamingResponse:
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


@router.post("/api/chat/resume")
def chat_resume(
    req: ChatResumeRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> StreamingResponse:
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
