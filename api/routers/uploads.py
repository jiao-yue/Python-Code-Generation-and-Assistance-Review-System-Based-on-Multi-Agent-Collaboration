"""附件与知识库路由：多文件上传解析、MD5 去重、导入 RAG 与知识文档列表。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from api.deps import CurrentUser
from config import settings
from services.files.document_parser import UploadError
from services.files.upload_service import upload_service
from services.rag.rag_retriever import rag_retriever

router = APIRouter(tags=["附件与知识库"])

# 索引刷新失败后，即使用户重传的是重复附件，也必须允许再次尝试刷新。
_knowledge_refresh_pending = False


@router.post("/uploads")
async def upload_attachments(
    files: Annotated[list[UploadFile], File()],
    _current_user: CurrentUser,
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


@router.get("/knowledge/documents")
def list_knowledge_documents(_current_user: CurrentUser) -> dict[str, Any]:
    """列出已导入 RAG 的上传附件；内置 Markdown 不在此重复展示。"""
    try:
        documents = upload_service.list_records(knowledge_only=True)
    except UploadError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"documents": documents, "total": len(documents)}