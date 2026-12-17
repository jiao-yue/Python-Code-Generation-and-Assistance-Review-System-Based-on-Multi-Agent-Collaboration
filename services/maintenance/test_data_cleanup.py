"""测试数据收尾清理。

约定：测试模式（环境变量 ``TEST_MODE=1``）下，服务生成的会话编号统一带
``test_`` 前缀；测试脚本创建的评测批次名称也以 ``test_`` 开头。
清理只删除这两类明确带前缀的数据，绝不按时间、标题或模糊匹配删除真实会话。
"""

from __future__ import annotations

from typing import Any

import pymysql

from config import settings

TEST_ID_PREFIX = "test_"


def _connect() -> pymysql.connections.Connection:
    """创建独立连接；调用方负责关闭，避免影响常驻服务的长连接。"""
    return pymysql.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        database=settings.DB_NAME,
        charset=settings.DB_CHARSET,
    )


def _test_rows(cur, table: str, key: str, prefix: str = TEST_ID_PREFIX) -> list[Any]:
    """读取某张表中以测试前缀开头的编号；在 Python 侧判断，避免 LIKE 转义歧义。"""
    cur.execute(f"SELECT {key} FROM `{table}`")
    return [row[0] for row in cur.fetchall() if str(row[0]).startswith(prefix)]


def cleanup_test_data() -> dict[str, int]:
    """删除测试会话与测试评测批次，返回各表受影响行数。

    只处理带 ``test_`` 前缀的记录。删除消息后调用 ``renumber_messages``，
    保持消息主键连续，与正常删除会话的行为一致。
    """
    counts = {
        "chat_conversations": 0,
        "chat_messages": 0,
        "users": 0,
        "experiment_batches": 0,
        "experiment_runs": 0,
        "defect_metrics": 0,
    }
    conversation_ids: list[str] = []
    batch_ids: list[int] = []

    conn = _connect()
    try:
        with conn.cursor() as cur:
            conversation_ids = _test_rows(cur, "chat_conversations", "conversation_id")
            if conversation_ids:
                placeholders = ",".join(["%s"] * len(conversation_ids))
                cur.execute(
                    f"DELETE FROM `chat_messages` WHERE conversation_id IN ({placeholders})",
                    conversation_ids,
                )
                counts["chat_messages"] = cur.rowcount
                cur.execute(
                    f"DELETE FROM `chat_conversations` WHERE conversation_id IN ({placeholders})",
                    conversation_ids,
                )
                counts["chat_conversations"] = cur.rowcount

            cur.execute("SELECT id, username FROM users")
            user_ids = [
                row[0] for row in cur.fetchall() if str(row[1]).startswith(TEST_ID_PREFIX)
            ]
            if user_ids:
                placeholders = ",".join(["%s"] * len(user_ids))
                cur.execute(
                    f"DELETE FROM `users` WHERE id IN ({placeholders})",
                    user_ids,
                )
                counts["users"] = cur.rowcount

            batch_ids = _test_rows(cur, "experiment_batches", "id")
            if batch_ids:
                placeholders = ",".join(["%s"] * len(batch_ids))
                cur.execute(
                    f"DELETE FROM `experiment_runs` WHERE batch_id IN ({placeholders})",
                    batch_ids,
                )
                counts["experiment_runs"] = cur.rowcount
                cur.execute(
                    f"DELETE FROM `defect_metrics` WHERE batch_id IN ({placeholders})",
                    batch_ids,
                )
                counts["defect_metrics"] = cur.rowcount
                cur.execute(
                    f"DELETE FROM `experiment_batches` WHERE id IN ({placeholders})",
                    batch_ids,
                )
                counts["experiment_batches"] = cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    if conversation_ids:
        # 延迟导入，避免测试环境没有数据库时模块导入阶段就建立连接。
        from services.chat.chat_memory import chat_memory

        if chat_memory.available:
            chat_memory.renumber_messages()
    return counts
