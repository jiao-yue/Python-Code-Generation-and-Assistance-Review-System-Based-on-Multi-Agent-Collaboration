"""SSE 流式响应、历史上下文与输入拼装工具。"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from typing import Any

from fastapi import HTTPException

from graph.chat_graph import stream_chat_pipeline
from models.chat_schemas import ChatPipelineResult
from services.chat.chat_memory import chat_memory
from services.files.document_parser import UploadError
from services.files.upload_service import AttachmentText, upload_service


def _sse_line(data: dict[str, Any]) -> str:
    """把一条数据包装成 SSE 的 data 行。"""
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _next_turn_no(conversation_id: str) -> int:
    """计算该会话下一轮的轮次序号（已有用户消息数 + 1）。"""
    existing = chat_memory.get_conversation(conversation_id)
    if not existing:
        return 1
    user_turns = sum(1 for m in existing["messages"] if m["role"] == "user")
    return user_turns + 1


def _clip_text(text: str, limit: int = 600) -> str:
    """裁剪超长历史片段，避免聊天上下文被整段代码撑爆。"""
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _result_summary_for_chat(data: dict[str, Any], limit: int = 600) -> str:
    """把上一轮生成/审核结果压缩成一小段摘要，供后续聊天追问使用。"""
    intent = data.get("intent") or data.get("mode")
    if intent == "review":
        rep = data.get("final_review") or {}
        if not rep:
            return ""
        lines = [f"【上一轮代码审核】结论：{'通过' if rep.get('passed') else '需修复'}"]
        if rep.get("summary"):
            lines.append(f"摘要：{rep['summary']}")
        for index, item in enumerate((rep.get("items") or [])[:5], start=1):
            lines.append(
                f"{index}. [{item.get('severity', '')}·{item.get('view', '')}] "
                f"{item.get('issue_type', '')}：{item.get('description', '')}"
            )
        return _clip_text("\n".join(lines), limit)
    if intent == "generate":
        req = data.get("requirement") or {}
        parts = [
            f"【上一轮代码生成】语言：{data.get('language') or 'python'}，"
            f"状态：{data.get('status') or ''}"
        ]
        if req.get("title"):
            parts.append(f"功能：{req['title']}")
        if req.get("restated_requirement"):
            parts.append(f"需求：{req['restated_requirement']}")
        if data.get("project_name"):
            parts.append(f"项目：{data['project_name']}")
        rep = data.get("final_review") or {}
        if rep.get("summary"):
            parts.append(f"审核：{rep['summary']}")
        result = data.get("final_pytest") or {}
        if result:
            parts.append(
                f"测试/检查：通过 {result.get('passed', 0)}/{result.get('total', 0)}"
            )
        return _clip_text("\n".join(parts), limit)
    return ""


def _recent_chat_history(
    conversation_id: str,
    limit: int = 8,
    user_id: int | None = None,
) -> list[dict[str, str]]:
    """读取会话中最近的对话上下文，供普通聊天在两种模式下都能连续追问。

    收集用户文本消息、普通聊天的助手回复，以及上一轮生成/审核结果的简要摘要，
    长代码会裁剪，避免把提示词撑爆。
    """
    existing = chat_memory.get_conversation(conversation_id, user_id=user_id)
    if not existing:
        return []
    history: list[dict[str, str]] = []
    for message in existing["messages"]:
        role = message.get("role")
        kind = message.get("kind")
        if role == "user" and kind == "text":
            content = str(message.get("text", "")).strip()
            if content:
                history.append({"role": "user", "content": _clip_text(content)})
        elif role == "assistant" and kind == "result":
            data = message.get("data") or {}
            reply = str(data.get("chat_reply", "")).strip()
            if reply:
                history.append({"role": "assistant", "content": _clip_text(reply, 800)})
                continue
            summary = _result_summary_for_chat(data)
            if summary:
                history.append({"role": "assistant", "content": summary})
    return history[-limit:]


def _get_attachments(attachment_ids: list[str]) -> list[AttachmentText]:
    """读取并校验附件；解析/清单错误统一转成 HTTP 400。"""
    try:
        return upload_service.attachments_for_chat(attachment_ids)
    except (UploadError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _generation_input(requirement: str, attachments: list[AttachmentText]) -> str:
    """把附件正文作为有明确来源的需求材料拼入生成链路。"""
    parts = [requirement.strip()] if requirement.strip() else []
    parts.extend(
        f"【附件：{attachment.filename}】\n{attachment.text}" for attachment in attachments
    )
    return "\n\n".join(parts)


def _review_input(code: str, attachments: list[AttachmentText]) -> str:
    """把代码附件按文件边界拼接；注释分隔符不会破坏 Python 语法。"""
    parts = [code.strip()] if code.strip() else []
    parts.extend(
        f"# ===== 附件：{attachment.filename} =====\n{attachment.text}"
        for attachment in attachments
    )
    return "\n\n".join(parts)


# ===========================================================================
# 流式生成器：把图的阶段事件转成 SSE，并在结束时持久化
# ===========================================================================
def chat_event_stream(
    mode: str,
    conversation_id: str,
    raw_requirement: str,
    pasted_code: str,
    pasted_test: str,
    persist_title: str,
    thread_id: str = "",
    answers: list[dict[str, str]] | None = None,
    skip_interrupt: bool = False,
    result_only: bool = False,
    chat_history: list[dict[str, str]] | None = None,
    scope: str = "all",
    persist_mode: str | None = None,
    user_id: int | None = None,
) -> Iterator[str]:
    """执行图并逐段 yield SSE 文本。

    :param answers: 用户补充回答；不为 None 时从中断点恢复执行
    :param skip_interrupt: 恢复执行时不再重复中断（问题已经回答过）
    :param result_only: 只写助手结果，不重复写用户原始需求（恢复场景使用）
    :param chat_history: 普通聊天的多轮上下文（对话式入口使用）
    :param scope: 对话入口作用域：all / generate / review
    :param persist_mode: 会话落库使用的模式（默认与图模式一致）
    :param user_id: 会话归属用户 ID；新建会话时写入 chat_conversations.user_id
    """
    save_mode = persist_mode or mode
    try:
        final_payload: dict[str, Any] | None = None
        for event in stream_chat_pipeline(
            mode=mode,
            raw_requirement=raw_requirement,
            pasted_code=pasted_code,
            pasted_test=pasted_test,
            thread_id=thread_id,
            answers=answers,
            skip_interrupt=skip_interrupt,
            chat_history=chat_history,
            scope=scope,
        ):
            if event["type"] == "interrupt":
                # 需求存在必须澄清的歧义：保存问题卡片并结束本次流，等待用户回答
                value = event.get("value") or {}
                questions = list(value.get("questions", []))
                turn_no = _next_turn_no(conversation_id)
                chat_memory.save_clarification(
                    conversation_id=conversation_id,
                    mode=save_mode,
                    user_text=raw_requirement,
                    payload={"questions": questions, "thread_id": event.get("thread_id", "")},
                    turn_no=turn_no,
                    title=persist_title,
                    user_id=user_id,
                )
                yield _sse_line(
                    {
                        "type": "interrupt",
                        "conversation_id": conversation_id,
                        "thread_id": event.get("thread_id", ""),
                        "questions": questions,
                    }
                )
                return
            if event["type"] == "stage":
                # 阶段事件：透传进度文案与增量结果，前端边收边渲染
                yield _sse_line(
                    {
                        "type": "stage",
                        "node": event["node"],
                        "label": event["label"],
                        "solution_code": event["solution_code"],
                        "round": event["round"],
                        "partial": event.get("partial"),
                    }
                )
            else:
                # 最终状态：序列化后持久化，并作为结果事件推送
                final_payload = ChatPipelineResult.from_state(event["state"]).to_frontend()
                turn_no = _next_turn_no(conversation_id)
                if result_only:
                    chat_memory.save_assistant_result(
                        conversation_id, final_payload, turn_no, persist_title
                    )
                else:
                    chat_memory.save_result(
                        conversation_id=conversation_id,
                        mode=save_mode,
                        user_text=raw_requirement,
                        result=final_payload,
                        turn_no=turn_no,
                        title=persist_title,
                        user_id=user_id,
                    )
                yield _sse_line(
                    {
                        "type": "result",
                        "conversation_id": conversation_id,
                        "data": final_payload,
                    }
                )
        if final_payload is None:
            yield _sse_line({"type": "error", "message": "未产生任何结果，请重试。"})
    except Exception as exc:  # 运行期异常：以错误事件返回，前端可直接展示
        message = f"{type(exc).__name__}: {exc}"
        # 记忆失败不应影响错误事件的返回，用 suppress 显式忽略记忆层异常
        with contextlib.suppress(Exception):
            if result_only:
                chat_memory.add_message(
                    conversation_id,
                    "assistant",
                    "error",
                    message,
                    _next_turn_no(conversation_id),
                )
            else:
                chat_memory.save_error(
                    conversation_id,
                    raw_requirement,
                    message,
                    _next_turn_no(conversation_id),
                    user_id=user_id,
                )
        yield _sse_line({"type": "error", "message": message})
