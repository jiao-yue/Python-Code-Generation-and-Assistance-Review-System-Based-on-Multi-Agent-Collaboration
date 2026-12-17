"""会话管理路由：会话列表、新建、读取、重命名、删除与结果导出。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from api.deps import CurrentUser
from api.schemas.conversations import CreateConversationRequest, RenameRequest
from services.chat.chat_memory import chat_memory
from services.export.export_service import (
    ExportError,
    ExportTooLarge,
    build_conversation_export,
)

router = APIRouter(prefix="/conversations", tags=["会话"])


@router.get("")
def list_conversations(current_user: CurrentUser) -> dict[str, Any]:
    """返回当前登录用户的持久化会话列表（按更新时间倒序）。"""
    return {
        "conversations": chat_memory.list_conversations(user_id=int(current_user["id"]))
    }


@router.post("")
def create_conversation(
    req: CreateConversationRequest, current_user: CurrentUser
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


@router.get("/{conversation_id}")
def get_conversation(conversation_id: str, current_user: CurrentUser) -> dict[str, Any]:
    """返回当前用户的单个会话；不存在或不属于本人时返回 404。"""
    conversation = chat_memory.get_conversation(
        conversation_id, user_id=int(current_user["id"])
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="会话不存在或数据库不可用")
    return conversation


@router.get("/{conversation_id}/export")
def export_conversation(
    conversation_id: str,
    current_user: CurrentUser,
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


@router.patch("/{conversation_id}")
def rename_conversation(
    conversation_id: str, req: RenameRequest, current_user: CurrentUser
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


@router.delete("/{conversation_id}")
def delete_conversation(conversation_id: str, current_user: CurrentUser) -> dict[str, Any]:
    """删除当前用户的会话及其全部消息；不存在的会话保持幂等成功。"""
    if not chat_memory.available:
        raise HTTPException(status_code=503, detail="数据库不可用，无法删除")
    user_id = int(current_user["id"])
    deleted = chat_memory.delete_conversation(conversation_id, user_id=user_id)
    if not deleted and chat_memory.get_conversation_meta(conversation_id) is not None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"status": "deleted", "id": conversation_id}