"""项目统一启动入口：集中完成配置初始化、FastAPI 应用组装与服务启动。

包含全部启动项：
1. 加载 config.settings（读取 .env，并自动创建运行期目录）；
2. 创建 FastAPI 应用，注册 CORS 中间件、全部 API 路由、前端静态资源与首页；
3. 解析命令行参数（监听地址、端口），检查端口占用后通过 Uvicorn 启动服务。

用法（项目根目录）：
    python main.py
    python main.py --host 127.0.0.1 --port 8000
    uvicorn main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import argparse
import socket

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from api.auth import router as auth_router
from api.routes import router
from config import settings

__all__ = ["app", "create_app", "main"]


def create_app() -> FastAPI:
    """创建 FastAPI 应用实例：CORS、路由注册、静态资源与首页托管。"""
    application = FastAPI(
        title="多智能体 Python 代码生成与审查系统 API",
        version="2.1.0",
    )

    # 跨域（CORS）：默认放行任意来源，前端可独立部署 / 本地调试；可通过 .env 的
    # CORS_ORIGINS 收紧白名单。浏览器规范不允许“来源 * + 携带凭证”同时生效，
    # 因此这里做兜底：来源仍是 * 时强制关闭 allow_credentials。
    allow_credentials = settings.CORS_ALLOW_CREDENTIALS and "*" not in settings.CORS_ORIGINS
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=allow_credentials,
        allow_methods=settings.CORS_ALLOW_METHODS,
        allow_headers=settings.CORS_ALLOW_HEADERS,
        # 跨域下载导出 ZIP 时，前端需要读取 Content-Disposition 才能获取文件名
        expose_headers=["Content-Disposition"],
        max_age=settings.CORS_MAX_AGE,
    )

    application.include_router(auth_router)
    application.include_router(router)

    web_dir = settings.WEB_DIR
    if web_dir.exists():
        application.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    @application.get("/")
    def index() -> FileResponse:
        """返回前端首页 web/index.html。"""
        index_path = web_dir / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="前端页面不存在（web/index.html）")
        return FileResponse(index_path)

    return application


# 模块级应用对象：兼容 `uvicorn main:app` 与 `python main.py` 两种启动方式。
app = create_app()


def _port_in_use(host: str, port: int) -> bool:
    """检查目标端口是否已被占用（用于给出友好的启动提示）。"""
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with socket.create_connection((probe_host, port), timeout=0.3):
            return True
    except OSError:
        return False


def main() -> None:
    """解析启动参数并运行 FastAPI 服务。"""
    parser = argparse.ArgumentParser(description="启动多智能体 Python 代码生成与审查系统")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    args = parser.parse_args()

    if _port_in_use(args.host, args.port):
        raise SystemExit(
            f"端口 {args.port} 已被占用。请先关闭占用该端口的进程，"
            f"或使用 python main.py --port {args.port + 1} 启动。"
        )

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
