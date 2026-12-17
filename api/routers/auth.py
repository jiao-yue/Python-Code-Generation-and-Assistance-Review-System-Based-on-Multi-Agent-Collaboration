"""用户认证路由与注册/登录/资料/改密接口。

公开接口（无需登录）：
- POST /api/auth/register 注册并自动登录
- POST /api/auth/login    用户名密码登录
需登录接口（Authorization: Bearer <token>）：
- GET   /api/auth/me        获取当前用户资料
- PATCH /api/auth/me        修改显示名称 / 邮箱
- PUT   /api/auth/password  校验旧密码后修改密码

JWT 校验依赖位于 api/deps.py；本模块只负责认证业务与参数校验。
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, HTTPException

from api.deps import CurrentUser, unauthorized
from api.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    UpdateProfileRequest,
)
from services.auth.security import create_access_token
from services.auth.user_store import UserExistsError, user_store

router = APIRouter(prefix="/auth", tags=["认证"])

_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.\-\u4e00-\u9fff]{3,32}$")
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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
        raise unauthorized("用户名或密码错误")
    return _auth_response(user)


@router.get("/me")
def me(current_user: CurrentUser) -> dict[str, Any]:
    """返回当前登录用户的公开资料。"""
    return current_user


@router.patch("/me")
def update_me(req: UpdateProfileRequest, current_user: CurrentUser) -> dict[str, Any]:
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
    req: ChangePasswordRequest, current_user: CurrentUser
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