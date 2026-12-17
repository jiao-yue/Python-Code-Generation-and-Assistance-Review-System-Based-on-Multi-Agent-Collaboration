"""项目统一启动入口：集中完成配置初始化、FastAPI 应用组装与服务启动。

包含全部启动项：
1. 加载 config.settings（读取 .env，并自动创建运行期目录）；
2. 创建 FastAPI 应用，注册 CORS 中间件、全部 API 路由、前端静态资源与首页；
3. 解析命令行参数（监听地址、端口、热重载、调试日志、环境自检），
   检查端口占用后通过 Uvicorn 启动服务。

用法（项目根目录）：
    python main.py                                      # 正常启动（0.0.0.0:8000）
    python main.py --host 127.0.0.1 --port 8000         # 指定监听地址与端口
    python main.py --reload --debug                     # 本地调试：热重载 + 调试日志
    python main.py --doctor                             # 只做环境自检后退出
    uvicorn main:app --host 0.0.0.0 --port 8000         # 兼容 uvicorn 直接启动
"""

from __future__ import annotations

import argparse
import socket

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from api.routers import api_router
from config import settings

__all__ = ["app", "build_parser", "create_app", "main"]

# 热重载时监听的目录/需要排除的运行期目录（避免扫描 .venv、storage 等大目录）
_RELOAD_EXCLUDES = [
    ".venv",
    "venv",
    "storage",
    "_work",
    ".doc_edit_work",
    ".idea",
    ".vscode",
    ".pytest_cache",
    ".ruff_cache",
    "tests",
    "evaluation",
    "docs",
    "knowledge",
    "web",
    "__pycache__",
]


def create_app() -> FastAPI:
    """创建 FastAPI 应用实例：CORS、路由注册、静态资源与首页托管。"""
    application = FastAPI(
        title="多智能体 Python 代码生成与审查系统 API",
        version="2.2.0",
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

    # 模块化路由统一挂载在 /api 下：system / auth / conversations / uploads / chat
    application.include_router(api_router)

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


def build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器（独立成函数便于测试与复用）。"""
    parser = argparse.ArgumentParser(description="启动多智能体 Python 代码生成与审查系统")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument(
        "--reload",
        action="store_true",
        help="开启热重载：修改后端 .py 文件后自动重启服务（本地调试推荐）",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="输出更详细的调试日志（Uvicorn log level=debug）",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="只做环境自检（模型、MySQL、端口、前端文件）并退出，不启动服务",
    )
    return parser


def _print_startup_banner(host: str, port: int, reload_enabled: bool, debug_enabled: bool) -> None:
    """打印常用访问地址与当前生效模型，启动后不必再翻文档找链接。"""
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    provider, _api_key, _base_url, model = settings.resolve_llm_provider()
    base_url = f"http://{display_host}:{port}"
    print("=" * 64)
    print(" 多智能体 Python 代码生成与审查系统")
    print(f" 首页      : {base_url}/")
    print(f" 接口文档  : {base_url}/docs")
    print(f" 健康检查  : {base_url}/api/health")
    print(f" 生效模型  : {provider} / {model}")
    print(f" 热重载    : {'开启（修改 .py 自动重启）' if reload_enabled else '关闭'}")
    print(f" 调试日志  : {'开启（debug）' if debug_enabled else '普通（info）'}")
    print("=" * 64)


def main() -> None:
    """解析启动参数并运行 FastAPI 服务。"""
    parser = build_parser()
    args = parser.parse_args()

    if args.doctor:
        from scripts.doctor import run_doctor

        raise SystemExit(run_doctor())

    if _port_in_use(args.host, args.port):
        raise SystemExit(
            f"端口 {args.port} 已被占用。请先关闭占用该端口的进程，"
            f"或使用 python main.py --port {args.port + 1} 启动。"
        )

    _print_startup_banner(args.host, args.port, args.reload, args.debug)
    log_level = "debug" if args.debug else "info"

    if args.reload:
        # reload 模式必须传入导入字符串，Uvicorn 才能在独立子进程中重新加载应用。
        uvicorn.run(
            "main:app",
            host=args.host,
            port=args.port,
            reload=True,
            reload_dirs=[str(settings.BASE_DIR)],
            reload_includes=["*.py"],
            reload_excludes=_RELOAD_EXCLUDES,
            log_level=log_level,
        )
    else:
        uvicorn.run(app, host=args.host, port=args.port, log_level=log_level)


if __name__ == "__main__":
    main()