"""清理 Chroma 遗留的旧 HNSW 索引目录。

Chroma 在删除并重建集合时会保留旧的分段目录（32 位 UUID 文件夹）。
这些目录不再被当前集合引用，只会占用磁盘；本脚本读取 chroma.sqlite3
中的 segments 表，只删除不在当前分段列表里的 UUID 目录。

用法（项目根目录）：
    python -m scripts.cleanup_rag
"""

from __future__ import annotations

import sqlite3
import uuid

from config import settings


def main() -> int:
    rag_dir = settings.RAG_DIR
    sqlite_path = rag_dir / "chroma.sqlite3"
    if not sqlite_path.exists():
        print("没有 chroma.sqlite3，跳过")
        return 0

    conn = sqlite3.connect(sqlite_path)
    try:
        active_ids = {row[0] for row in conn.execute("SELECT id FROM segments").fetchall()}
    finally:
        conn.close()

    removed = []
    for path in rag_dir.iterdir():
        if not path.is_dir():
            continue
        try:
            uuid.UUID(path.name)
        except ValueError:
            continue
        if path.name in active_ids:
            continue
        resolved = path.resolve()
        if rag_dir.resolve() not in resolved.parents:
            raise RuntimeError(f"拒绝删除向量库目录之外的路径：{resolved}")
        size = sum(item.stat().st_size for item in resolved.rglob("*") if item.is_file())
        for item in sorted(resolved.rglob("*"), reverse=True):
            if item.is_file():
                item.unlink()
            elif item.is_dir():
                item.rmdir()
        resolved.rmdir()
        removed.append((path.name, size))

    for name, size in removed:
        print(f"已删除旧分段 {name}（{size} 字节）")
    if not removed:
        print("没有需要清理的旧分段")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
