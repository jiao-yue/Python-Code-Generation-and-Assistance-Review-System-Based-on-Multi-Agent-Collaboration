"""认证模块请求体模型。"""

from __future__ import annotations

from pydantic import BaseModel


class RegisterRequest(BaseModel):
    """POST /api/auth/register 的请求体：注册并自动登录。"""

    username: str
    password: str
    display_name: str = ""
    email: str = ""


class LoginRequest(BaseModel):
    """POST /api/auth/login 的请求体。"""

    username: str
    password: str


class UpdateProfileRequest(BaseModel):
    """PATCH /api/auth/me 的请求体：更新当前用户资料（只改传入字段）。"""

    display_name: str | None = None
    email: str | None = None


class ChangePasswordRequest(BaseModel):
    """PUT /api/auth/password 的请求体：修改当前用户密码。"""

    old_password: str
    new_password: str