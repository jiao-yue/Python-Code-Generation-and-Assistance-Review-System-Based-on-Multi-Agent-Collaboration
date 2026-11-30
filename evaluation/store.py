"""实验数据 MySQL 持久化。

表结构：
    experiment_batches：一次实验批次（消融/缺陷评测），记录名称、分组、题目数；
    experiment_runs   ：消融逐题结果（G1–G5 每道题一行）；
    defect_metrics    ：缺陷评测的 Recall/FPR 汇总（rules/llm/combined 各一行）。

CSV 仍然是交付物；数据库用于长期保存、按批次查询和论文复现。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pymysql

from config import settings
from evaluation.schema import DefectMetrics, EvaluationRun, GroupSummary


def _connect() -> pymysql.connections.Connection:
    """建立短连接；调用方负责关闭。"""
    return pymysql.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        database=settings.DB_NAME,
        charset=settings.DB_CHARSET,
        autocommit=True,
        cursorclass=pymysql.cursors.DictCursor,
    )


def ensure_schema() -> None:
    """幂等创建实验表；库不存在时先建库。"""
    server = pymysql.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        charset=settings.DB_CHARSET,
        autocommit=True,
    )
    try:
        with server.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{settings.DB_NAME}` "
                f"DEFAULT CHARACTER SET {settings.DB_CHARSET}"
            )
    finally:
        server.close()

    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS experiment_batches (
                    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
                    name        VARCHAR(128) NOT NULL UNIQUE,
                    kind        VARCHAR(32) NOT NULL,
                    group_list  VARCHAR(128) NOT NULL DEFAULT '',
                    tasks_count INT NOT NULL DEFAULT 0,
                    notes       TEXT NULL,
                    output_dir  VARCHAR(512) NULL,
                    created_at  DATETIME NOT NULL
                ) CHARACTER SET utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS experiment_runs (
                    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
                    batch_id        BIGINT NOT NULL,
                    task_id         VARCHAR(128) NOT NULL,
                    group_name      VARCHAR(16) NOT NULL,
                    sample_idx      INT NOT NULL DEFAULT 0,
                    status          VARCHAR(32) NOT NULL,
                    pass_before     DECIMAL(6,4) NOT NULL DEFAULT 0,
                    pass_after      DECIMAL(6,4) NOT NULL DEFAULT 0,
                    runnable_before TINYINT(1) NOT NULL DEFAULT 0,
                    runnable_after  TINYINT(1) NOT NULL DEFAULT 0,
                    tests_total     INT NOT NULL DEFAULT 0,
                    tests_passed    INT NOT NULL DEFAULT 0,
                    repair_rounds   INT NOT NULL DEFAULT 0,
                    converged       TINYINT(1) NOT NULL DEFAULT 0,
                    error           TEXT NULL,
                    transcript      LONGTEXT NULL,
                    created_at      DATETIME NOT NULL,
                    INDEX idx_batch (batch_id),
                    INDEX idx_task (task_id)
                ) CHARACTER SET utf8mb4
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS defect_metrics (
                    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
                    batch_id      BIGINT NOT NULL,
                    mode          VARCHAR(16) NOT NULL,
                    n_buggy       INT NOT NULL,
                    n_clean       INT NOT NULL,
                    true_positive INT NOT NULL,
                    false_negative INT NOT NULL,
                    false_positive INT NOT NULL,
                    true_negative INT NOT NULL,
                    recall        DECIMAL(6,4) NOT NULL,
                    fpr           DECIMAL(6,4) NOT NULL,
                    created_at    DATETIME NOT NULL,
                    INDEX idx_batch (batch_id)
                ) CHARACTER SET utf8mb4
                """
            )
    finally:
        conn.close()


def _insert_batch(
    name: str, kind: str, groups: list[str], tasks_count: int, notes: str, output_dir: str
) -> tuple[int, Any]:
    """插入批次并返回 (batch_id, connection)；连接交给调用方关闭。"""
    ensure_schema()
    conn = _connect()
    now = datetime.now()
    with conn.cursor() as cur:
        try:
            cur.execute(
                "INSERT INTO experiment_batches "
                "(name, kind, group_list, tasks_count, notes, output_dir, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (name, kind, ",".join(groups), tasks_count, notes, output_dir, now),
            )
            batch_id = int(cur.lastrowid)
        except pymysql.err.IntegrityError:
            # 同名批次重复执行时复用已有记录，不覆盖历史数据。
            cur.execute("SELECT id FROM experiment_batches WHERE name=%s", (name,))
            row = cur.fetchone()
            if not row:
                raise
            batch_id = int(row["id"])
    return batch_id, conn


def save_experiment_batch(
    name: str,
    groups: list[str],
    tasks_count: int,
    notes: str,
    runs: list[EvaluationRun],
    summaries: list[GroupSummary],
    output_dir: str,
) -> int | None:
    """保存消融批次与逐题结果；数据库不可用时返回 None。"""
    try:
        batch_id, conn = _insert_batch(name, "ablation", groups, tasks_count, notes, output_dir)
        now = datetime.now()
        try:
            with conn.cursor() as cur:
                # 同名批次可能重复跑：先清掉该批次旧明细，保留批次行本身。
                cur.execute("DELETE FROM experiment_runs WHERE batch_id=%s", (batch_id,))
                rows = [
                    (
                        batch_id,
                        run.task_id,
                        run.group,
                        run.sample_idx,
                        run.status,
                        run.pass_at_1_before,
                        run.pass_at_1_after,
                        int(run.runnable_before),
                        int(run.runnable_after),
                        run.tests_total,
                        run.tests_passed,
                        run.repair_rounds,
                        int(run.converged),
                        run.error,
                        json.dumps(run.transcript, ensure_ascii=False),
                        now,
                    )
                    for run in runs
                ]
                cur.executemany(
                    "INSERT INTO experiment_runs "
                    "(batch_id, task_id, group_name, sample_idx, status, pass_before, pass_after, "
                    "runnable_before, runnable_after, tests_total, tests_passed, repair_rounds, "
                    "converged, error, transcript, created_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    rows,
                )
                # 汇总也写入批次备注，便于不查明细也能看到关键指标。
                summary_text = json.dumps(
                    [item.model_dump() for item in summaries], ensure_ascii=False
                )
                cur.execute(
                    "UPDATE experiment_batches SET notes=%s WHERE id=%s",
                    (f"{notes}\nsummary={summary_text}", batch_id),
                )
        finally:
            conn.close()
        return batch_id
    except Exception as exc:
        print(f"[ExperimentStore] 保存消融批次失败：{type(exc).__name__}: {exc}")
        return None


def save_defect_batch(
    name: str,
    cases_count: int,
    notes: str,
    metrics: list[DefectMetrics],
    output_dir: str,
) -> int | None:
    """保存缺陷评测批次与三种模式的 Recall/FPR。"""
    try:
        batch_id, conn = _insert_batch(
            name, "defects", ["rules", "llm", "combined"], cases_count, notes, output_dir
        )
        now = datetime.now()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM defect_metrics WHERE batch_id=%s", (batch_id,))
                cur.executemany(
                    "INSERT INTO defect_metrics "
                    "(batch_id, mode, n_buggy, n_clean, true_positive, false_negative, "
                    "false_positive, true_negative, recall, fpr, created_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    [
                        (
                            batch_id,
                            item.mode,
                            item.n_buggy,
                            item.n_clean,
                            item.true_positive,
                            item.false_negative,
                            item.false_positive,
                            item.true_negative,
                            item.recall,
                            item.false_positive_rate,
                            now,
                        )
                        for item in metrics
                    ],
                )
        finally:
            conn.close()
        return batch_id
    except Exception as exc:
        print(f"[ExperimentStore] 保存缺陷批次失败：{type(exc).__name__}: {exc}")
        return None
