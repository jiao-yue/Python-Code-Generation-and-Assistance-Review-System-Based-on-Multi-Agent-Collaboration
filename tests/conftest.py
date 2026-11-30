"""pytest 收尾钩子：每轮测试结束后清理 test_ 前缀的测试数据。

测试本身全程离线运行，不会写 MySQL；该钩子用于兜底清理集成测试或
真实验证脚本留下的测试记录。数据库不可用时只打印提示，不让测试失败。
"""

from __future__ import annotations


def pytest_sessionfinish(session, exitstatus) -> None:
    """整个测试会话结束时执行一次，只删除明确带 test_ 前缀的记录。"""
    try:
        from services.test_data_cleanup import cleanup_test_data

        result = cleanup_test_data()
        if any(result.values()):
            print(f"[测试清理] 已删除测试数据：{result}")
    except Exception as exc:  # 数据库未启动或没有权限时不影响测试结果
        print(f"[测试清理] 跳过（{type(exc).__name__}: {exc}）")
