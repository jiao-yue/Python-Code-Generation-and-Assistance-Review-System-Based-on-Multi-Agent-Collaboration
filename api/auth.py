"""用户认证接口与 JWT 鉴权依赖。

公开接口（无需登录）：
- POST /api/auth/register 注册并自动登录
- POST /api/auth/login    用户名密码登录
需登录接口（Authorization: Bearer <token>）：
- GET   /api/auth/me        获取当前用户资料
- PATCH /api/auth/me        修改显示名称 / 邮箱
- PUT   /api/auth/password  校验旧密码后修改密码
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from api.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    UpdateProfileRequest,
)
from services.auth.security import TokenError, create_access_token, decode_access_token
from services.auth.user_store import UserExistsError, user_store

router = APIRouter(prefix="/api/auth", tags=["认证"])

# Swagger /docs 页面右上角会出现 Authorize 按钮，便于调试受保护接口
bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="登录或注册接口返回的 access_token，格式：Bearer <token>",
)

_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.\-\u4e00-\u9fff]{3,32}$")
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _unauthorized(detail: str) -> HTTPException:
    """统一 401 响应头，符合 Bearer 认证规范。"""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _clean_username(raw: str) -> str:
    username = raw.strip()
    if not _USERNAME_PATTERN.fullmatch(username):
        raise HTTPException(
            status_code=400,
            detail="用户名需为 3–32 位中文、字母、数字、下划线、点或短横线",
        )
    return username


def _validate_password(password: str, label: str = "密码") -> None:
    if len(password) < 6:
        raise HTTPException(status_code=400, detail=f"{label}至少需要 6 位")
    if len(password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail=f"{label}过长（最多 72 字节）")


def _clean_display_name(raw: str, fallback: str) -> str:
    display_name = raw.strip()
    if len(display_name) > 32:
        raise HTTPException(status_code=400, detail="显示名称最多 32 个字")
    return display_name or fallback


def _clean_email(raw: str) -> str:
    email = raw.strip()
    if email and (len(email) > 120 or not _EMAIL_PATTERN.fullmatch(email)):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    return email


def _auth_response(user: dict[str, Any]) -> dict[str, Any]:
    """签发 JWT 并返回前端所需的完整登录态。"""
    token, expires_in = create_access_token(int(user["id"]), str(user["username"]))
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": user,
    }


def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ] = None,
) -> dict[str, Any]:
    """FastAPI 依赖：从 Authorization Bearer Token 解析并校验当前用户。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("请先登录")
    try:
        payload = decode_access_token(credentials.credentials)
    except TokenError as exc:
        raise _unauthorized(f"登录状态无效或已过期：{exc}") from exc

    if not user_store.available:
        raise HTTPException(status_code=503, detail="用户数据库暂不可用，请稍后重试")
    try:
        user_id = int(str(payload.get("sub", "")))
    except ValueError as exc:
        raise _unauthorized("Token 用户标识无效") from exc
    user = user_store.get_by_id(user_id)
    if user is None:
        raise _unauthorized("用户不存在或已被删除")
    return user


@router.post("/register")
def register(req: RegisterRequest) -> dict[str, Any]:
    """注册新用户并直接返回 JWT，减少“注册后再登录一次”的步骤。"""
    if not user_store.available:
        raise HTTPException(status_code=503, detail="用户数据库暂不可用，请稍后重试")
    username = _clean_username(req.username)
    _validate_password(req.password)
    display_name = _clean_display_name(req.display_name, username)
    email = _clean_email(req.email)
    try:
        user = user_store.create_user(
            username=username,
            password=req.password,
            display_name=display_name,
            email=email,
        )
    except UserExistsError as exc:
        raise HTTPException(
            status_code=409, detail="用户名已存在，请直接登录或更换一个用户名"
        ) from exc
    return _auth_response(user)


@router.post("/login")
def login(req: LoginRequest) -> dict[str, Any]:
    """校验账号密码并签发 JWT；用户名或密码错误统一返回 401。"""
    if not user_store.available:
        raise HTTPException(status_code=503, detail="用户数据库暂不可用，请稍后重试")
    username = req.username.strip()
    if not username or not req.password:
        raise HTTPException(status_code=400, detail="请输入用户名和密码")
    user = user_store.authenticate(username, req.password)
    if user is None:
        raise _unauthorized("用户名或密码错误")
    return _auth_response(user)


@router.get("/me")
def me(
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """返回当前登录用户的公开资料。"""
    return current_user


@router.patch("/me")
def update_me(
    req: UpdateProfileRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """更新当前用户资料（显示名称 / 邮箱），只修改请求中传入的字段。"""
    if not user_store.available:
        raise HTTPException(status_code=503, detail="用户数据库暂不可用，请稍后重试")
    display_name = None
    email = None
    if req.display_name is not None:
        display_name = _clean_display_name(req.display_name, current_user["username"])
    if req.email is not None:
        email = _clean_email(req.email)
    updated = user_store.update_profile(
        int(current_user["id"]), display_name=display_name, email=email
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return updated


@router.put("/password")
def change_password(
    req: ChangePasswordRequest,
    current_user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """修改当前用户密码：先校验旧密码，再写入新密码哈希。"""
    if not user_store.available:
        raise HTTPException(status_code=503, detail="用户数据库暂不可用，请稍后重试")
    if not req.old_password:
        raise HTTPException(status_code=400, detail="请输入当前密码")
    _validate_password(req.new_password, "新密码")
    user_id = int(current_user["id"])
    if not user_store.verify_user_password(user_id, req.old_password):
        raise HTTPException(status_code=400, detail="当前密码不正确")
    if req.old_password == req.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与当前密码相同")
    user_store.update_password(user_id, req.new_password)
    return {"status": "changed", "message": "密码修改成功"}
