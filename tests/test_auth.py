"""用户登录、JWT 鉴权与用户数据隔离测试。

1. 纯单元测试：bcrypt 密码哈希、HS256 JWT 签发/校验、篡改与过期拒绝；
2. 接口集成测试（需要本机 MySQL）：注册、登录、当前用户、资料修改、改密、
   未登录 401，以及两个用户之间的会话 CRUD 隔离。
"""

from __future__ import annotations

import time
import uuid

import pytest
from fastapi.testclient import TestClient

from config import settings
from services.auth.security import (
    TokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from services.auth.user_store import user_store


def test_password_hash_is_salted_and_verifiable() -> None:
    """同一密码两次哈希结果不同（随机盐），且都能通过校验。"""
    first = hash_password("Passw0rd!")
    second = hash_password("Passw0rd!")
    assert first != second
    assert "Passw0rd!" not in first
    assert verify_password("Passw0rd!", first)
    assert not verify_password("wrong-password", first)
    assert not verify_password("Passw0rd!", "not-a-bcrypt-hash")


def test_jwt_roundtrip_and_tamper_rejection() -> None:
    """标准三段式 JWT 可正常解码，载荷被篡改或签名不符时必须拒绝。"""
    token, expires_in = create_access_token(42, "alice")
    assert expires_in == settings.JWT_EXPIRE_MINUTES * 60
    assert token.count(".") == 2

    payload = decode_access_token(token)
    assert payload["sub"] == "42"
    assert payload["username"] == "alice"
    assert payload["exp"] > payload["iat"]

    header, body, signature = token.split(".")
    tampered = f"{header}.{body}.{signature[:-1]}{'A' if signature[-1] != 'A' else 'B'}"
    with pytest.raises(TokenError):
        decode_access_token(tampered)
    with pytest.raises(TokenError):
        decode_access_token("not-a-jwt")
    with pytest.raises(TokenError):
        decode_access_token("a.b.c")


def test_expired_jwt_is_rejected() -> None:
    """过期 Token 必须被拒绝。"""
    token, _ = create_access_token(7, "bob", expires_minutes=-1)
    time.sleep(0.01)
    with pytest.raises(TokenError, match="过期"):
        decode_access_token(token)


requires_mysql = pytest.mark.skipif(
    not user_store.available, reason="本机 MySQL 不可用，跳过认证接口集成测试"
)


@requires_mysql
def test_auth_register_login_profile_and_password_flow() -> None:
    """完整用户生命周期：注册自动登录、登录、资料修改、改密与旧密码失效。"""
    from main import app

    username = f"test_auth_{uuid.uuid4().hex[:8]}"
    password = "Passw0rd!"
    client = TestClient(app)

    # 未登录访问受保护接口必须 401
    assert client.get("/api/conversations").status_code == 401
    bad_login = client.post(
        "/api/auth/login", json={"username": username, "password": "x"}
    )
    assert bad_login.status_code == 401

    # 注册并直接拿到 JWT
    registered = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": password,
            "display_name": "测试同学",
            "email": "test@example.com",
        },
    )
    assert registered.status_code == 200, registered.text
    data = registered.json()
    assert data["token_type"] == "bearer"
    assert data["access_token"].count(".") == 2
    assert data["user"]["username"] == username
    assert data["user"]["display_name"] == "测试同学"
    assert "password_hash" not in data["user"]

    # 重复用户名返回 409
    duplicated = client.post(
        "/api/auth/register", json={"username": username, "password": password}
    )
    assert duplicated.status_code == 409

    # 密码错误 401，正确密码 200
    assert client.post(
        "/api/auth/login", json={"username": username, "password": "wrong-password"}
    ).status_code == 401
    logged_in = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert logged_in.status_code == 200
    token = logged_in.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 当前用户资料（JWT 鉴权）
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["username"] == username

    # 非法 Token 401
    bad_token = client.get(
        "/api/auth/me", headers={"Authorization": "Bearer bad.token.here"}
    )
    assert bad_token.status_code == 401

    # 修改显示名称与邮箱
    updated = client.patch(
        "/api/auth/me", headers=headers, json={"display_name": "新名字", "email": "new@example.com"}
    )
    assert updated.status_code == 200
    assert updated.json()["display_name"] == "新名字"
    assert updated.json()["email"] == "new@example.com"

    # 旧密码错误时拒绝改密；正确时改密成功
    bad_change = client.put(
        "/api/auth/password",
        headers=headers,
        json={"old_password": "bad-old", "new_password": "NewPassw0rd!"},
    )
    assert bad_change.status_code == 400
    changed = client.put(
        "/api/auth/password",
        headers=headers,
        json={"old_password": password, "new_password": "NewPassw0rd!"},
    )
    assert changed.status_code == 200
    assert client.post(
        "/api/auth/login", json={"username": username, "password": password}
    ).status_code == 401
    assert client.post(
        "/api/auth/login", json={"username": username, "password": "NewPassw0rd!"}
    ).status_code == 200


@requires_mysql
def test_conversations_are_isolated_between_users() -> None:
    """两个用户的会话 CRUD 完全隔离：不能查看、重命名或删除对方会话。"""
    from main import app

    client = TestClient(app)
    suffix = uuid.uuid4().hex[:8]
    users = []
    for index in (1, 2):
        response = client.post(
            "/api/auth/register",
            json={
                "username": f"test_iso{index}_{suffix}",
                "password": "Passw0rd!",
                "display_name": f"用户{index}",
            },
        )
        assert response.status_code == 200, response.text
        users.append(
            {
                "Authorization": f"Bearer {response.json()['access_token']}",
                "user": response.json()["user"],
            }
        )

    headers_a = {"Authorization": users[0]["Authorization"]}
    headers_b = {"Authorization": users[1]["Authorization"]}
    conversation_id = f"test_auth_conv_{suffix}"

    created = client.post(
        "/api/conversations",
        headers=headers_a,
        json={"conversation_id": conversation_id, "mode": "generate", "title": "A 的会话"},
    )
    assert created.status_code == 200

    # A 能看到并读取自己的会话
    listed = client.get("/api/conversations", headers=headers_a).json()["conversations"]
    assert any(item["id"] == conversation_id for item in listed)
    assert client.get(f"/api/conversations/{conversation_id}", headers=headers_a).status_code == 200
    assert client.patch(
        f"/api/conversations/{conversation_id}", headers=headers_a, json={"title": "改名"}
    ).status_code == 200

    # B 看不到 A 的会话，直接按 ID 访问/重命名/删除都返回 404
    listed_b = client.get("/api/conversations", headers=headers_b).json()["conversations"]
    assert all(item["id"] != conversation_id for item in listed_b)
    assert client.get(f"/api/conversations/{conversation_id}", headers=headers_b).status_code == 404
    assert client.patch(
        f"/api/conversations/{conversation_id}", headers=headers_b, json={"title": "越权"}
    ).status_code == 404
    denied_delete = client.delete(
        f"/api/conversations/{conversation_id}", headers=headers_b
    )
    assert denied_delete.status_code == 404

    # A 的会话未被 B 删除或改名
    still_there = client.get(f"/api/conversations/{conversation_id}", headers=headers_a)
    assert still_there.status_code == 200
    assert still_there.json()["title"] == "改名"

    # B 不能在聊天接口里复用 A 的会话编号
    blocked = client.post(
        "/api/chat/auto",
        headers=headers_b,
        json={
            "requirement": "你好",
            "conversation_id": conversation_id,
            "scope": "generate",
        },
    )
    assert blocked.status_code == 404

    # A 删除自己的会话成功
    deleted = client.delete(f"/api/conversations/{conversation_id}", headers=headers_a)
    assert deleted.status_code == 200
    assert client.get(f"/api/conversations/{conversation_id}", headers=headers_a).status_code == 404
