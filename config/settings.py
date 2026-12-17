"""
全局配置模块。

集中管理两类配置：
1. 路径与目录：运行期产物统一放在 storage/ 下，启动时自动创建；
2. 大模型与数据库：敏感信息（API Key、数据库口令）从项目根目录的 .env 读取，
   不在代码里硬编码。

当未配置可用的大模型 Key 时，系统会自动回退到本地 Ollama（无需 API Key）；
显式开启 FORCE_MOCK 或设置 LLM_PROVIDER=mock 时进入离线模式，用确定性兜底逻辑
跑通整条链路，保证在没有网络时也能演示与测试。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# 路径配置
# ---------------------------------------------------------------------------
# 项目根目录（本文件位于 <root>/config/settings.py，向上一级即根目录）
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# 运行期产物目录（生成的临时工程、日志、结果等），均不提交到 Git
STORAGE_DIR: Path = BASE_DIR / "storage"
GENERATED_DIR: Path = STORAGE_DIR / "generated"  # 每次运行的独立 Python 工程
LOGS_DIR: Path = STORAGE_DIR / "logs"
RESULTS_DIR: Path = STORAGE_DIR / "results"

# 前端静态资源目录（由 FastAPI 托管 web/index.html、app.js、styles.css）
WEB_DIR: Path = BASE_DIR / "web"

# 审核知识库（随代码提交）与向量索引（运行期产物，自动重建）
KNOWLEDGE_DIR: Path = BASE_DIR / "knowledge"
RAG_DIR: Path = STORAGE_DIR / "rag"
# 用户上传的原件、提取文本和 MD5 清单（运行期数据，不提交到 Git）
UPLOAD_DIR: Path = STORAGE_DIR / "uploads"
UPLOAD_MANIFEST_PATH: Path = UPLOAD_DIR / "manifest.json"

# 自动创建运行期目录，避免后续写文件时因目录不存在而报错
for _directory in (STORAGE_DIR, GENERATED_DIR, LOGS_DIR, RESULTS_DIR, RAG_DIR, UPLOAD_DIR):
    _directory.mkdir(parents=True, exist_ok=True)

# 加载根目录 .env（包含 DeepSeek / 火山方舟的 API Key）
load_dotenv(BASE_DIR / ".env")


# ---------------------------------------------------------------------------
# 大模型配置（DeepSeek / 火山方舟 / Ollama 本地模型 / 内置 Mock）
# ---------------------------------------------------------------------------
LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "deepseek").lower()
# 可选值：deepseek / doubao / ollama / mock
LLM_MODEL: str = os.getenv("LLM_MODEL", "deepseek-chat")
LLM_TEMPERATURE: float = float(os.getenv("LLM_TEMPERATURE", "0.0"))  # 固定温度，结果可复现
# 默认 8192：代码/网页类长输出在 2048 时容易被截断成不完整 JSON。
LLM_MAX_TOKENS: int = int(os.getenv("LLM_MAX_TOKENS", "8192"))
LLM_TIMEOUT: int = int(os.getenv("LLM_TIMEOUT", "60"))
LLM_MAX_RETRIES: int = int(os.getenv("LLM_MAX_RETRIES", "3"))  # JSON 解析失败/超时的重试次数

DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

DOUBAO_API_KEY: str = os.getenv("DOUBAO_API_KEY", "")
DOUBAO_BASE_URL: str = os.getenv("DOUBAO_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3")
DOUBAO_ENDPOINT_ID: str = os.getenv("DOUBAO_ENDPOINT_ID", "")

# 本地 Ollama：走原生 /api/chat 接口，不需要 API Key。
# 地址填服务根地址（不带 /v1）；模型名必须与 `ollama list` 中的名称一致。
OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
OLLAMA_API_KEY: str = os.getenv("OLLAMA_API_KEY", "")  # 仅远程/带鉴权的 Ollama 需要
OLLAMA_TIMEOUT: int = int(os.getenv("OLLAMA_TIMEOUT", "600"))  # 本地生成较慢，单独给足超时
OLLAMA_MAX_TOKENS: int = int(os.getenv("OLLAMA_MAX_TOKENS", "8192"))
OLLAMA_NUM_CTX: int = int(os.getenv("OLLAMA_NUM_CTX", "16384"))  # 上下文窗口
# qwen3.5 默认会先输出思考过程，耗时长；默认关闭，需要推理时设为 1。
OLLAMA_THINK: bool = os.getenv("OLLAMA_THINK", "0") == "1"
OLLAMA_KEEP_ALIVE: str = os.getenv("OLLAMA_KEEP_ALIVE", "30m")  # 生成完继续驻留显存/内存

# 全局开关：置 1 时强制离线，不访问任何外部大模型
FORCE_MOCK: bool = os.getenv("FORCE_MOCK", "0") == "1"


def get_ollama_endpoint() -> tuple[str, str, str, str]:
    """返回本地 Ollama 的生效配置 (provider, api_key, base_url, model)。"""
    return (
        "ollama",
        OLLAMA_API_KEY.strip(),
        OLLAMA_BASE_URL.strip() or "http://127.0.0.1:11434",
        OLLAMA_MODEL.strip() or "qwen3.5:4b",
    )


def resolve_llm_provider() -> tuple[str, str, str, str]:
    """解析实际生效的模型提供方，返回 (provider, api_key, base_url, model)。

    选择规则：
    1. ``FORCE_MOCK=1`` 或 ``LLM_PROVIDER=mock``：显式使用离线 Mock；
    2. ``LLM_PROVIDER=ollama``：显式使用本地 Ollama；
    3. 云端提供方（deepseek / doubao）必须配置对应的非空 API Key 才可用；
       未配置 Key、Key 为空白或 provider 非法时，自动回退到本地 Ollama，
       不再退回 Mock，保证没有云端模型配置也能直接使用本地模型。
    """
    if FORCE_MOCK:
        return "mock", "", "", LLM_MODEL
    provider = (LLM_PROVIDER or "").strip().lower()
    if provider == "mock":
        return "mock", "", "", LLM_MODEL
    if provider == "ollama":
        # Key 只用于可选鉴权；为空也保持“在线”，由本地服务提供模型。
        return get_ollama_endpoint()
    if provider == "doubao":
        api_key = DOUBAO_API_KEY.strip()
        if api_key:
            model = DOUBAO_ENDPOINT_ID.strip() or "deepseek-v4-pro-ga-260813"
            return "doubao", api_key, DOUBAO_BASE_URL.strip(), model
        return get_ollama_endpoint()
    if provider in ("deepseek", ""):
        api_key = DEEPSEEK_API_KEY.strip()
        if api_key:
            return "deepseek", api_key, DEEPSEEK_BASE_URL.strip(), LLM_MODEL
        return get_ollama_endpoint()
    # 未知 provider 同样回退本地 Ollama，避免静默落到 Mock 或错误云端地址。
    return get_ollama_endpoint()


def get_llm_endpoint() -> tuple[str, str, str]:
    """兼容旧调用：返回当前生效模型的 (api_key, base_url, model)。

    未配置可用云端模型时自动返回本地 Ollama 配置，详见 ``resolve_llm_provider``。
    """
    _provider, api_key, base_url, model = resolve_llm_provider()
    return api_key, base_url, model


# ---------------------------------------------------------------------------
# MySQL 数据库配置（用于持久化保存会话与每轮结果）
# ---------------------------------------------------------------------------
DB_HOST: str = os.getenv("DB_HOST", "localhost")
DB_PORT: int = int(os.getenv("DB_PORT", "3306"))
DB_USER: str = os.getenv("DB_USER", "root")
DB_PASSWORD: str = os.getenv("DB_PASSWORD", "")
# 库名含空格，SQL 中必须使用反引号：`graduation project`
DB_NAME: str = os.getenv("DB_NAME", "graduation project")
DB_CHARSET: str = "utf8mb4"

# 测试模式：开启后，服务自动生成的会话编号带 test_ 前缀。
# 测试结束时只清理这个前缀的会话，普通用户会话不受影响。
TEST_MODE: bool = os.getenv("TEST_MODE", "0") == "1"


# ---------------------------------------------------------------------------
# 用户登录与 JWT 鉴权配置（用户、会话归属均持久化到 MySQL）
# ---------------------------------------------------------------------------
# 生产环境务必在 .env 中设置随机长密钥（例如 `openssl rand -hex 32`），
# 不要沿用开发期默认值；修改密钥会使已签发的旧 Token 全部失效。
JWT_SECRET_KEY: str = os.getenv(
    "JWT_SECRET_KEY", "dev-only-change-me-code-review-secret-2026"
)
JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
# Token 默认有效期 7 天（分钟）；登录后前端自动携带 Bearer Token。
JWT_EXPIRE_MINUTES: int = int(os.getenv("JWT_EXPIRE_MINUTES", str(7 * 24 * 60)))


# ---------------------------------------------------------------------------
# FastAPI 跨域（CORS）配置
# ---------------------------------------------------------------------------
# 允许跨域访问的前端来源，逗号分隔；默认 * 表示不限制（本地开发/演示方便）。
# 生产部署建议改成明确域名，例如：CORS_ORIGINS=https://your.domain,http://127.0.0.1:5173
CORS_ORIGINS: list[str] = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "*").split(",")
    if origin.strip()
] or ["*"]
# 是否允许浏览器携带 Cookie 等凭证；仅在 CORS_ORIGINS 不是 * 时生效。
# 浏览器规范不允许“通配来源 + 携带凭证”同时出现，代码里会做兜底降级。
CORS_ALLOW_CREDENTIALS: bool = os.getenv("CORS_ALLOW_CREDENTIALS", "0") == "1"
# 允许的请求方法与请求头，逗号分隔；默认 * 表示放行所有方法与请求头。
CORS_ALLOW_METHODS: list[str] = [
    item.strip() for item in os.getenv("CORS_ALLOW_METHODS", "*").split(",") if item.strip()
] or ["*"]
CORS_ALLOW_HEADERS: list[str] = [
    item.strip() for item in os.getenv("CORS_ALLOW_HEADERS", "*").split(",") if item.strip()
] or ["*"]
# 浏览器缓存预检（OPTIONS）结果的时间（秒）。
CORS_MAX_AGE: int = int(os.getenv("CORS_MAX_AGE", "600"))


# ---------------------------------------------------------------------------
# 流程收敛配置
# ---------------------------------------------------------------------------
MAX_ROUNDS: int = int(os.getenv("MAX_ROUNDS", "3"))  # 最大修复轮次
PYTEST_TIMEOUT: int = int(os.getenv("PYTEST_TIMEOUT", "120"))  # pytest 子进程超时（秒）

# 三视角审查：spec / security / logic 各自独立调用大模型，再合并问题。
# 关闭后回退到单次 review_code 调用，便于对比与排查限流问题。
REVIEW_PARALLEL: bool = os.getenv("REVIEW_PARALLEL", "1") == "1"
REVIEW_MAX_WORKERS: int = int(os.getenv("REVIEW_MAX_WORKERS", "4"))
# 第四路仲裁：仅当三视角结果在同行出现严重度/类型冲突时才调用一次模型。
# 关闭后图链路与缺陷评测都退化为“三视角 + 规则去重”，用于 G5 有/无仲裁消融。
REVIEW_ARBITRATION: bool = os.getenv("REVIEW_ARBITRATION", "1") == "1"
# 单次仲裁最多处理多少组冲突，避免一次提示词过长；超出的组仍走确定性去重。
REVIEW_ARBITRATION_MAX_GROUPS: int = int(os.getenv("REVIEW_ARBITRATION_MAX_GROUPS", "6"))
# 评测结果导出上限；防止异常大的会话把内存打满。
EXPORT_MAX_BYTES: int = int(os.getenv("EXPORT_MAX_BYTES", str(20 * 1024 * 1024)))


# ---------------------------------------------------------------------------
# 评测与消融实验配置
# ---------------------------------------------------------------------------
EVAL_DIR: Path = BASE_DIR / "evaluation"
# 当前数据集规模：HumanEval 50 + MBPP 50 + 自建 10 = 110 题。
EVAL_DEFAULT_LIMIT: int = int(os.getenv("EVAL_DEFAULT_LIMIT", "110"))
# 论文实验默认重复采样次数（3 次可报告均值±标准差与置信区间）。
EVAL_DEFAULT_SAMPLES: int = int(os.getenv("EVAL_DEFAULT_SAMPLES", "3"))
EVAL_MAX_ROUNDS: int = int(os.getenv("EVAL_MAX_ROUNDS", str(MAX_ROUNDS)))
EVAL_PYTEST_TIMEOUT: int = int(os.getenv("EVAL_PYTEST_TIMEOUT", str(PYTEST_TIMEOUT)))


# ---------------------------------------------------------------------------
# RAG 检索配置（Chroma 向量库）
# ---------------------------------------------------------------------------
RAG_COLLECTION: str = os.getenv("RAG_COLLECTION", "code_review_kb")
RAG_EMBED_DIM: int = int(os.getenv("RAG_EMBED_DIM", "512"))  # 本地哈希向量维度
RAG_TOP_K: int = int(os.getenv("RAG_TOP_K", "4"))  # 审核时最多注入的片段数
RAG_GENERATE_TOP_K: int = int(os.getenv("RAG_GENERATE_TOP_K", "3"))  # 生成时最多注入的片段数
RAG_MIN_SCORE: float = float(os.getenv("RAG_MIN_SCORE", "0.08"))  # 低于该相关度的片段丢弃
# 查询扩展：一次检索最多使用几个查询变体（原始查询 + 同义词扩展）
RAG_QUERY_VARIANTS: int = int(os.getenv("RAG_QUERY_VARIANTS", "2"))
# MMR 多样性重排：1.0 只看相关度，越小越强调片段之间的差异
RAG_MMR_LAMBDA: float = float(os.getenv("RAG_MMR_LAMBDA", "0.85"))


# ---------------------------------------------------------------------------
# 附件上传与文档解析（Word / Excel / PDF / 图片 OCR）
# ---------------------------------------------------------------------------
UPLOAD_MAX_FILES: int = int(os.getenv("UPLOAD_MAX_FILES", "5"))
UPLOAD_MAX_FILE_BYTES: int = int(os.getenv("UPLOAD_MAX_FILE_BYTES", str(20 * 1024 * 1024)))
UPLOAD_MAX_TEXT_CHARS: int = int(os.getenv("UPLOAD_MAX_TEXT_CHARS", "200000"))
UPLOAD_CHAT_FILE_CHARS: int = int(os.getenv("UPLOAD_CHAT_FILE_CHARS", "12000"))
UPLOAD_CHAT_TOTAL_CHARS: int = int(os.getenv("UPLOAD_CHAT_TOTAL_CHARS", "30000"))
UPLOAD_PDF_MAX_PAGES: int = int(os.getenv("UPLOAD_PDF_MAX_PAGES", "100"))
UPLOAD_EXCEL_MAX_ROWS: int = int(os.getenv("UPLOAD_EXCEL_MAX_ROWS", "10000"))
UPLOAD_MAX_IMAGE_PIXELS: int = int(os.getenv("UPLOAD_MAX_IMAGE_PIXELS", "40000000"))
UPLOAD_MAX_UNCOMPRESSED_BYTES: int = int(
    os.getenv("UPLOAD_MAX_UNCOMPRESSED_BYTES", str(100 * 1024 * 1024))
)
# 旧版 .doc 需要外部 Office/LibreOffice，不在跨平台链路中静默伪支持。
UPLOAD_ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".docx",
        ".xlsx",
        ".xls",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".bmp",
        ".webp",
        ".tif",
        ".tiff",
        ".txt",
        ".py",
        ".md",
        ".csv",
        ".json",
        ".log",
    }
)
