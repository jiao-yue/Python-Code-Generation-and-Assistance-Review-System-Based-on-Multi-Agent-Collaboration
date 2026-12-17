"""系统状态路由：健康检查（模型提供方、运行模式、记忆与知识库状态）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from config import settings
from services.chat.chat_memory import chat_memory
from services.rag.rag_retriever import rag_retriever

router = APIRouter(tags=["系统"])


@router.get("/health")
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