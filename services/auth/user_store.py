"""用户仓库：基于 MySQL 的用户表 CRUD 与登录校验。

表 users 保存用户名、bcrypt 密码哈希、显示名称、邮箱与登录时间。
所有查询只返回公开字段，密码哈希仅在登录校验内部使用，不会返回给前端。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pymysql

from config import settings
from services.auth.security import hash_password, verify_password


class UserExistsError(Exception):
    """用户名已被占用。"""


class UserStore:
    """MySQL 用户仓库（短连接，每次操作独立连接）。"""

    def __init__(self) -> None:
        self.available = False
        try:
            self._ensure_database()
            self._ensure_tables()
            self.available = True
        except Exception as exc:
            print(f"[UserStore] MySQL 不可用，用户登录功能已停用：{exc}")

    def _connect(self, database: str | None = None) -> pymysql.connections.Connection:
        return pymysql.connect(
            host=settings.DB_HOST,
            port=settings.DB_PORT,
            user=settings.DB_USER,
            password=settings.DB_PASSWORD,
            database=database or settings.DB_NAME,
            charset=settings.DB_CHARSET,
            autocommit=True,
        )

    def _ensure_database(self) -> None:
        conn = self._connect(database=None)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{settings.DB_NAME}` "
                    f"DEFAULT CHARACTER SET {settings.DB_CHARSET}"
                )
        finally:
            conn.close()

    def _ensure_tables(self) -> None:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id            BIGINT AUTO_INCREMENT PRIMARY KEY,
                        username      VARCHAR(50) NOT NULL UNIQUE,
                        password_hash VARCHAR(255) NOT NULL,
                        display_name  VARCHAR(80) NOT NULL DEFAULT '',
                        email         VARCHAR(120) NOT NULL DEFAULT '',
                        created_at    DATETIME NOT NULL,
                        updated_at    DATETIME NOT NULL,
                        last_login_at DATETIME NULL
                    ) CHARACTER SET utf8mb4
                    """
                )
        finally:
            conn.close()

    @staticmethod
    def _public(row: dict[str, Any]) -> dict[str, Any]:
        """去掉密码哈希，并统一把时间转成 ISO 字符串。"""
        last_login = row.get("last_login_at")
        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row.get("display_name") or row["username"],
            "email": row.get("email") or "",
            "created_at": row["created_at"].isoformat()
            if isinstance(row.get("created_at"), datetime)
            else row.get("created_at"),
            "last_login_at": last_login.isoformat()
            if isinstance(last_login, datetime)
            else last_login,
        }

    def create_user(
        self,
        username: str,
        password: str,
        display_name: str = "",
        email: str = "",
    ) -> dict[str, Any]:
        """注册新用户；用户名唯一键冲突时抛出 UserExistsError。"""
        now = datetime.now()
        password_hash = hash_password(password)
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                try:
                    cur.execute(
                        "INSERT INTO users "
                        "(username, password_hash, display_name, email, created_at, updated_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s)",
                        (username, password_hash, display_name or username, email, now, now),
                    )
                except pymysql.err.IntegrityError as exc:
                    raise UserExistsError("用户名已存在") from exc
                user_id = cur.lastrowid
        finally:
            conn.close()
        user = self.get_by_id(int(user_id))
        if user is None:
            raise RuntimeError("用户创建后读取失败")
        return user

    def _get_row(self, where: str, value: Any) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            with conn.cursor(pymysql.cursors.DictCursor) as cur:
                cur.execute(
                    "SELECT id, username, password_hash, display_name, email, "
                    f"created_at, updated_at, last_login_at FROM users WHERE {where}=%s",
                    (value,),
                )
                return cur.fetchone()
        finally:
            conn.close()

    def get_by_id(self, user_id: int) -> dict[str, Any] | None:
        """按用户 ID 读取公开资料。"""
        row = self._get_row("id", user_id)
        return self._public(row) if row else None

    def get_by_username(self, username: str) -> dict[str, Any] | None:
        """按用户名读取公开资料。"""
        row = self._get_row("username", username)
        return self._public(row) if row else None

    def authenticate(self, username: str, password: str) -> dict[str, Any] | None:
        """校验用户名与密码；成功时刷新最后登录时间并返回公开资料。"""
        row = self._get_row("username", username)
        if row is None or not verify_password(password, row["password_hash"]):
            return None
        now = datetime.now()
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET last_login_at=%s WHERE id=%s",
                    (now, row["id"]),
                )
        finally:
            conn.close()
        row["last_login_at"] = now
        return self._public(row)

    def update_profile(
        self,
        user_id: int,
        display_name: str | None = None,
        email: str | None = None,
    ) -> dict[str, Any] | None:
        """更新显示名称或邮箱（只修改传入的字段），返回最新公开资料。"""
        fields: list[str] = []
        params: list[Any] = []
        if display_name is not None:
            fields.append("display_name=%s")
            params.append(display_name)
        if email is not None:
            fields.append("email=%s")
            params.append(email)
        if not fields:
            return self.get_by_id(user_id)
        fields.append("updated_at=%s")
        params.append(datetime.now())
        params.append(user_id)
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                affected = cur.execute(
                    f"UPDATE users SET {', '.join(fields)} WHERE id=%s",
                    params,
                )
        finally:
            conn.close()
        if affected <= 0 and self.get_by_id(user_id) is None:
            return None
        return self.get_by_id(user_id)

    def update_password(self, user_id: int, new_password: str) -> bool:
        """写入新的密码哈希；用户不存在返回 False。"""
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT password_hash FROM users WHERE id=%s",
                    (user_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return False
                cur.execute(
                    "UPDATE users SET password_hash=%s, updated_at=%s WHERE id=%s",
                    (hash_password(new_password), datetime.now(), user_id),
                )
        finally:
            conn.close()
        return True

    def verify_user_password(self, user_id: int, password: str) -> bool:
        """校验指定用户当前密码（修改密码前验明身份）。"""
        row = self._get_row("id", user_id)
        return bool(row and verify_password(password, row["password_hash"]))


# 模块级单例：导入时建表，供认证接口与鉴权依赖复用
user_store = UserStore()
