"""手动清理测试数据：只删除带 test_ 前缀的会话与评测批次。

用法（项目根目录）：
    python -m scripts.cleanup_test_data
"""

from __future__ import annotations

import json

from services.maintenance.test_data_cleanup import cleanup_test_data


def main() -> int:
    result = cleanup_test_data()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
