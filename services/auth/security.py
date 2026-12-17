"""认证安全工具：bcrypt 密码哈希与标准 HS256 JWT 签发/校验。

JWT 使用标准的三段式结构（Header.Payload.Signature），签名算法为 HS256，
仅依赖 Python 标准库 hmac/hashlib/base64/json，无需额外安装 JWT 库。
Token 载荷包含 sub（用户 ID）、username、iat（签发时间）、exp（过期时间）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import bcrypt

from config import settings


class TokenError(ValueError):
    """JWT 缺失、格式错误、签名不匹配或已过期。"""


def _b64url_encode(raw: bytes) -> str:
    """Base64URL 编码并去掉末尾填充（符合 RFC 7515）。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    """Base64URL 解码，自动补齐缺失的填充。"""
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def hash_password(password: str) -> str:
    """用 bcrypt 生成加盐密码哈希；数据库只保存哈希，不保存明文。"""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """校验明文密码与 bcrypt 哈希是否匹配；格式异常时安全返回 False。"""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, TypeError):
        return False


def _sign(signing_input: str) -> str:
    """使用配置的 JWT 密钥对 Header.Payload 做 HMAC-SHA256 签名。"""
    digest = hmac.new(
        settings.JWT_SECRET_KEY.encode("utf-8"),
        signing_input.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return _b64url_encode(digest)


def create_access_token(
    user_id: int,
    username: str,
    expires_minutes: int | None = None,
) -> tuple[str, int]:
    """签发 JWT，返回 (token, 有效期秒数)。"""
    now = int(time.time())
    minutes = settings.JWT_EXPIRE_MINUTES if expires_minutes is None else expires_minutes
    expires_in = int(minutes) * 60
    header = {"alg": settings.JWT_ALGORITHM, "typ": "JWT"}
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "username": username,
        "iat": now,
        "exp": now + expires_in,
    }
    segments = [
        _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8")),
        _b64url_encode(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ),
    ]
    signing_input = ".".join(segments)
    return f"{signing_input}.{_sign(signing_input)}", expires_in


def decode_access_token(token: str) -> dict[str, Any]:
    """校验 JWT 签名与有效期，返回载荷；任何异常统一转换为 TokenError。"""
    try:
        header_b64, payload_b64, signature = token.split(".")
    except (AttributeError, ValueError) as exc:
        raise TokenError("Token 格式不正确") from exc

    signing_input = f"{header_b64}.{payload_b64}"
    expected = _sign(signing_input)
    if not hmac.compare_digest(expected, signature):
        raise TokenError("Token 签名无效")

    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
    except (ValueError, json.JSONDecodeError) as exc:
        raise TokenError("Token 内容无法解析") from exc

    if header.get("alg") != settings.JWT_ALGORITHM or header.get("typ") != "JWT":
        raise TokenError("Token 算法不受支持")
    if not isinstance(payload, dict):
        raise TokenError("Token 载荷无效")

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(exp) <= int(time.time()):
        raise TokenError("Token 已过期")
    if not payload.get("sub"):
        raise TokenError("Token 缺少用户标识")
    return payload
