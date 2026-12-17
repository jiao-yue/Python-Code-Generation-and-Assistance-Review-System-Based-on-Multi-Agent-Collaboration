"""FastAPI 跨域（CORS）功能测试。

覆盖三类场景：
1. 浏览器预检请求（OPTIONS）能拿到放行头；
2. 带 Origin 的普通请求返回 Access-Control-Allow-Origin；
3. 导出 ZIP 时暴露 Content-Disposition，便于前端跨域读取文件名。

全程不依赖真实大模型与数据库。
运行：python -m pytest tests/test_cors.py -q
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from config import settings


def test_cors_preflight_allows_origin() -> None:
    """预检请求应返回 200，并带上允许来源、方法与请求头的响应头。"""
    from main import app

    client = TestClient(app)
    response = client.options(
        "/api/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "*"
    assert response.headers.get("access-control-allow-methods")


def test_cors_simple_request_returns_allow_origin() -> None:
    """带 Origin 的实际请求应返回 Access-Control-Allow-Origin。"""
    from main import app

    client = TestClient(app)
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "*"


def test_cors_exposes_content_disposition_header() -> None:
    """跨域导出 ZIP 时，需要把 Content-Disposition 暴露给前端脚本。"""
    from main import app

    client = TestClient(app)
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 200
    expose = response.headers.get("access-control-expose-headers", "")
    assert "Content-Disposition" in expose


def test_cors_credentials_disabled_with_wildcard_origin() -> None:
    """来源为 * 时不应开启 allow_credentials，符合浏览器 CORS 规范。"""
    from main import app

    client = TestClient(app)
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.headers.get("access-control-allow-origin") == "*"
    # 通配来源场景下不能返回凭证允许头，否则浏览器会拒绝响应
    assert response.headers.get("access-control-allow-credentials") is None


def test_cors_settings_have_default_wildcard() -> None:
    """默认配置应放行任意来源，方法与请求头默认也放行。"""
    assert settings.CORS_ORIGINS == ["*"]
    assert settings.CORS_ALLOW_METHODS == ["*"]
    assert settings.CORS_ALLOW_HEADERS == ["*"]
    assert settings.CORS_MAX_AGE >= 0
