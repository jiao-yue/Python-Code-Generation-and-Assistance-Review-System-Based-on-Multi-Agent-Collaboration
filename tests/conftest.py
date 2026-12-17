"""pytest 公共夹具与收尾钩子。

- 业务接口已启用 JWT 鉴权：`client` 夹具用 FastAPI dependency_overrides
  注入一个固定的测试用户，避免每个接口测试都去数据库注册账号；
  `tests/test_auth.py` 不使用该夹具，直接验证真实的注册/登录/JWT 流程。
- 每轮测试结束后清理 test_ 前缀的测试数据（含测试用户）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

TEST_USER = {
    "id": 900001,
    "username": "test_fixture_user",
    "display_name": "测试用户",
    "email": "",
}


@pytest.fixture
def client():
    """已登录测试用户的 TestClient（跳过真实用户表查询，业务接口照常执行）。"""
    from api.auth import get_current_user
    from main import app

    app.dependency_overrides[get_current_user] = lambda: dict(TEST_USER)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def pytest_sessionfinish(session, exitstatus) -> None:
    """整个测试会话结束时执行一次，只删除明确带 test_ 前缀的记录。"""
    try:
        from services.maintenance.test_data_cleanup import cleanup_test_data

        result = cleanup_test_data()
        if any(result.values()):
            print(f"[测试清理] 已删除测试数据：{result}")
    except Exception as exc:  # 数据库未启动或没有权限时不影响测试结果
        print(f"[测试清理] 跳过（{type(exc).__name__}: {exc}）")
