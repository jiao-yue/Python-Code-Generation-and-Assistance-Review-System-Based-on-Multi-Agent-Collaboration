"""FastAPI 公共依赖：JWT Bearer 鉴权与当前登录用户解析。

各业务路由模块统一从这里导入 `CurrentUser` / `get_current_user`，
避免鉴权逻辑散落在每个路由文件中。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from services.auth.security import TokenError, decode_access_token
from services.auth.user_store import user_store

# Swagger /docs 页面右上角会出现 Authorize 按钮，便于调试受保护接口
bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="登录或注册接口返回的 access_token，格式：Bearer <token>",
)


def unauthorized(detail: str) -> HTTPException:
    """统一 401 响应头，符合 Bearer 认证规范。"""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ] = None,
) -> dict[str, Any]:
    """FastAPI 依赖：从 Authorization Bearer Token 解析并校验当前用户。"""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized("请先登录")
    try:
        payload = decode_access_token(credentials.credentials)
    except TokenError as exc:
        raise unauthorized(f"登录状态无效或已过期：{exc}") from exc

    if not user_store.available:
        raise HTTPException(status_code=503, detail="用户数据库暂不可用，请稍后重试")
    try:
        user_id = int(str(payload.get("sub", "")))
    except ValueError as exc:
        raise unauthorized("Token 用户标识无效") from exc
    user = user_store.get_by_id(user_id)
    if user is None:
        raise unauthorized("用户不存在或已被删除")
    return user


# 路由函数参数注解：`current_user: CurrentUser` 即完成“必须登录”校验
CurrentUser = Annotated[dict[str, Any], Depends(get_current_user)]

__all__ = ["bearer_scheme", "CurrentUser", "get_current_user", "unauthorized"]