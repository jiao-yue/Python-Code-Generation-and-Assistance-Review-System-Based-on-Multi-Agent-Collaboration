"""FastAPI 模块化路由汇总：统一挂载到 /api 前缀下。

模块划分：
- system        GET  /api/health
- auth          /api/auth/*         注册、登录、资料、改密
- conversations /api/conversations* 会话 CRUD 与 ZIP 导出
- uploads       /api/uploads、/api/knowledge/documents
- chat          /api/chat/*         生成、审核、对话自动分流、澄清恢复（SSE）
"""

from __future__ import annotations

from fastapi import APIRouter

from api.routers import auth, chat, conversations, system, uploads

# 所有业务接口统一挂载在 /api 下，各子路由只声明自己的业务前缀与标签
api_router = APIRouter(prefix="/api")
api_router.include_router(system.router)
api_router.include_router(auth.router)
api_router.include_router(conversations.router)
api_router.include_router(uploads.router)
api_router.include_router(chat.router)

__all__ = ["api_router"]