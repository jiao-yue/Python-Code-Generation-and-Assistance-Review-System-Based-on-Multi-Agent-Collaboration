"""开发调试环境自检：一条命令检查模型、MySQL、端口、前端文件与调试工具。

用法（项目根目录）：
    python main.py --doctor
    python -m scripts.doctor

只做只读检查，不调用需要计费的大模型接口，也不会修改数据库数据。
"""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass

from config import settings

PASS = "通过"
WARN = "提醒"
FAIL = "失败"


@dataclass(frozen=True)
class CheckResult:
    """单项自检结果。"""

    status: str
    name: str
    detail: str
    hint: str = ""


def _check_python() -> CheckResult:
    version = sys.version_info
    version_text = sys.version.split()[0]
    in_venv = sys.prefix != sys.base_prefix
    if version < (3, 13):
        return CheckResult(
            WARN,
            "Python 版本",
            f"{version_text}（项目要求 Python 3.13+），解释器：{sys.executable}",
            "请使用项目 .venv 中的解释器：.venv/Scripts/python.exe main.py --doctor",
        )
    venv_text = "虚拟环境" if in_venv else "系统 Python"
    detail = f"{version_text} · {venv_text} · {sys.executable}"
    if not in_venv:
        return CheckResult(
            WARN,
            "Python 版本",
            detail,
            "建议使用项目虚拟环境：.venv/Scripts/python.exe main.py --reload",
        )
    return CheckResult(PASS, "Python 版本", detail)


def _check_env_file() -> CheckResult:
    env_path = settings.BASE_DIR / ".env"
    example_path = settings.BASE_DIR / ".env.example"
    if not env_path.exists():
        hint = "复制模板：Copy-Item .env.example .env，然后填入 MySQL 口令与模型 Key"
        if not example_path.exists():
            hint = "缺少 .env 与 .env.example，请从仓库恢复配置模板"
        return CheckResult(WARN, "配置文件", "未找到根目录 .env", hint)
    lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    entries = [
        line.split("=", 1)[0].strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    ]
    detail = f".env 已找到（{len(entries)} 项配置）"
    if not example_path.exists():
        return CheckResult(
            WARN, "配置文件", f"{detail}，但缺少 .env.example", "建议保留模板便于迁移"
        )
    return CheckResult(PASS, "配置文件", detail)


def _model_present(model: str, installed: list[str]) -> bool:
    """判断配置的 Ollama 模型是否已安装（兼容 name 与 name:latest 写法）。"""
    if not model:
        return False
    if model in installed or f"{model}:latest" in installed:
        return True
    if ":" not in model:
        return any(name.split(":")[0] == model for name in installed)
    return False


def _check_llm() -> CheckResult:
    configured = (settings.LLM_PROVIDER or "").strip().lower() or "deepseek"
    provider, api_key, base_url, model = settings.resolve_llm_provider()

    if provider == "mock":
        return CheckResult(
            PASS,
            "大模型",
            "当前为离线 Mock 模式（FORCE_MOCK=1 或 LLM_PROVIDER=mock），不访问外部模型",
        )

    if provider == "ollama":
        endpoint = f"{base_url.rstrip('/')}/api/tags"
        fallback_note = (
            ""
            if configured == "ollama"
            else f"（配置的 {configured} 无可用 Key，已自动回退本地 Ollama）"
        )
        try:
            with urllib.request.urlopen(endpoint, timeout=2.5) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            return CheckResult(
                WARN,
                "大模型",
                f"本地 Ollama 不可达（{endpoint}）：{exc}{fallback_note}",
                "先启动 Ollama（ollama serve / 打开桌面端），确认 OLLAMA_BASE_URL 正确",
            )
        raw_models = payload.get("models", []) if isinstance(payload, dict) else []
        installed = [
            str(item.get("name") or item.get("model") or "")
            for item in raw_models
            if isinstance(item, dict)
        ]
        if not _model_present(model, installed):
            names = "、".join(installed[:8]) if installed else "无"
            return CheckResult(
                WARN,
                "大模型",
                f"Ollama 已运行，但未找到模型 {model}{fallback_note}；已安装：{names}",
                f"执行 ollama pull {model}，或在 .env 中把 OLLAMA_MODEL 改成已安装的模型",
            )
        return CheckResult(
            PASS,
            "大模型",
            f"本地 Ollama / {model} 已就绪（{base_url}）{fallback_note}",
        )

    if not api_key:
        return CheckResult(
            WARN,
            "大模型",
            f"{provider} 未检测到 API Key",
            "在 .env 中填写对应 Key，或设置 LLM_PROVIDER=ollama 使用本地模型",
        )
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return CheckResult(
            FAIL,
            "大模型",
            f"{provider} 的接口地址不合法：{base_url}",
            "检查 .env 中 DEEPSEEK_BASE_URL / DOUBAO_BASE_URL 是否完整",
        )
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((parsed.hostname, port), timeout=3):
            pass
    except OSError as exc:
        return CheckResult(
            WARN,
            "大模型",
            f"{provider} / {model} 网络不可达（{parsed.hostname}:{port}）：{exc}",
            "检查网络或代理设置；离线调试可设置 FORCE_MOCK=1 或改用本地 Ollama",
        )
    return CheckResult(
        PASS,
        "大模型",
        f"{provider} / {model}（API Key 已配置，端点网络可达；自检不消耗调用额度）",
    )


def _check_mysql() -> CheckResult:
    try:
        import pymysql
    except Exception as exc:
        return CheckResult(
            WARN,
            "MySQL",
            f"未安装 pymysql：{exc}",
            "在项目虚拟环境执行 pip install -r requirements.txt",
        )
    try:
        conn = pymysql.connect(
            host=settings.DB_HOST,
            port=settings.DB_PORT,
            user=settings.DB_USER,
            password=settings.DB_PASSWORD,
            charset=settings.DB_CHARSET,
            connect_timeout=3,
            read_timeout=3,
            write_timeout=3,
        )
    except Exception as exc:
        return CheckResult(
            WARN,
            "MySQL",
            f"连接 {settings.DB_USER}@{settings.DB_HOST}:{settings.DB_PORT} 失败：{exc}",
            "确认 MySQL 服务已启动，并检查 .env 中 DB_HOST/DB_PORT/DB_USER/DB_PASSWORD",
        )
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW DATABASES LIKE %s", (settings.DB_NAME,))
            database_exists = cursor.fetchone() is not None
            if not database_exists:
                return CheckResult(
                    WARN,
                    "MySQL",
                    f"服务器已连接，但数据库 `{settings.DB_NAME}` 尚未创建",
                    "首次启动服务（python main.py）时会自动创建数据库与数据表",
                )
            escaped_name = settings.DB_NAME.replace("`", "``")
            cursor.execute(f"USE `{escaped_name}`")
            cursor.execute("SHOW TABLES")
            tables = sorted(str(row[0]) for row in cursor.fetchall())
    finally:
        conn.close()

    if "users" not in tables:
        return CheckResult(
            WARN,
            "MySQL",
            f"数据库 `{settings.DB_NAME}` 已存在（{len(tables)} 张表），但还没有 users 表",
            "先启动一次 python main.py，系统会自动建表",
        )
    return CheckResult(
        PASS,
        "MySQL",
        f"数据库 `{settings.DB_NAME}` 可连接，users 表已就绪（共 {len(tables)} 张表）",
    )


def _check_port(port: int = 8000) -> CheckResult:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            pass
    except OSError:
        return CheckResult(PASS, "服务端口", f"127.0.0.1:{port} 空闲，可直接启动")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if isinstance(payload, dict) and payload.get("status") == "ok":
            return CheckResult(
                PASS,
                "服务端口",
                f"127.0.0.1:{port} 已有本项目服务在运行（健康检查正常）",
                f"直接打开 http://127.0.0.1:{port}/ ；若要重启请先停止原进程",
            )
    except Exception:
        pass
    return CheckResult(
        WARN,
        "服务端口",
        f"127.0.0.1:{port} 已被其他程序占用",
        f"换端口启动：python main.py --port {port + 1}，或关闭占用该端口的程序",
    )


def _check_web() -> CheckResult:
    required = ("index.html", "app.js", "api.js", "styles.css")
    missing = [name for name in required if not (settings.WEB_DIR / name).exists()]
    if missing:
        return CheckResult(
            FAIL,
            "前端文件",
            f"缺少：{', '.join(missing)}（目录 {settings.WEB_DIR}）",
            "确认 web/ 目录完整，或从 GitHub 仓库恢复被删文件",
        )
    return CheckResult(PASS, "前端文件", f"web/ 静态资源齐全（{', '.join(required)}）")


def _check_storage() -> CheckResult:
    directories = (
        settings.STORAGE_DIR,
        settings.GENERATED_DIR,
        settings.LOGS_DIR,
        settings.RESULTS_DIR,
        settings.RAG_DIR,
        settings.UPLOAD_DIR,
    )
    missing = [str(path.name) for path in directories if not path.exists()]
    if missing:
        return CheckResult(
            WARN,
            "运行目录",
            f"storage/ 下缺少：{', '.join(missing)}",
            "启动服务时会自动创建；请确认项目目录有写入权限",
        )
    return CheckResult(PASS, "运行目录", f"storage/ 运行目录齐全（{len(directories)} 个）")


def _check_knowledge() -> CheckResult:
    if not settings.KNOWLEDGE_DIR.exists():
        return CheckResult(
            WARN,
            "审核知识库",
            "knowledge/ 目录不存在，RAG 检索将没有内置语料",
            "从仓库恢复 knowledge/ 目录，或仅依赖上传资料",
        )
    documents = list(settings.KNOWLEDGE_DIR.glob("*.md"))
    if not documents:
        return CheckResult(
            WARN,
            "审核知识库",
            "knowledge/ 目录下没有 .md 知识条目",
            "确认知识库文件完整",
        )
    return CheckResult(
        PASS, "审核知识库", f"knowledge/ 已就绪（{len(documents)} 篇 Markdown 语料）"
    )


def _check_dev_tools() -> CheckResult:
    available = [
        name for name in ("pytest", "ruff") if importlib.util.find_spec(name) is not None
    ]
    missing = [name for name in ("pytest", "ruff") if name not in available]
    if missing:
        return CheckResult(
            WARN,
            "调试工具",
            f"缺少：{', '.join(missing)}",
            "在项目虚拟环境执行 pip install -r requirements.txt",
        )
    return CheckResult(PASS, "调试工具", "pytest、ruff 可用（可直接运行测试与静态检查）")


def collect_checks() -> list[CheckResult]:
    """执行全部只读自检项。"""
    return [
        _check_python(),
        _check_env_file(),
        _check_llm(),
        _check_mysql(),
        _check_port(),
        _check_web(),
        _check_storage(),
        _check_knowledge(),
        _check_dev_tools(),
    ]


def report_checks(checks: list[CheckResult]) -> int:
    """打印自检结果，返回进程退出码（存在失败项时返回 1）。"""
    print("开发调试环境自检")
    print("-" * 72)
    for item in checks:
        print(f"[{item.status}] {item.name}：{item.detail}")
        if item.hint:
            print(f"        提示：{item.hint}")
    passed = sum(1 for item in checks if item.status == PASS)
    warned = sum(1 for item in checks if item.status == WARN)
    failed = sum(1 for item in checks if item.status == FAIL)
    print("-" * 72)
    print(f"自检完成：{passed} 项通过 / {warned} 项提醒 / {failed} 项失败")
    return 1 if failed else 0


def run_doctor() -> int:
    """运行自检并返回退出码，供 `python main.py --doctor` 调用。"""
    return report_checks(collect_checks())


if __name__ == "__main__":
    raise SystemExit(run_doctor())