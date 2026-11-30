"""评测任务加载与需求契约转换。"""

from __future__ import annotations

from pathlib import Path

from evaluation.schema import EvaluationTask
from models.chat_schemas import ConfirmedRequirement

DATASET_DIR = Path(__file__).resolve().parent / "datasets"
# 文件名不再带题目数，扩样后无需改加载代码；当前默认规模见 build_datasets.py。
DATASET_FILES = ("humaneval.jsonl", "mbpp.jsonl", "self10.jsonl")


def load_tasks(source: str | None = None, limit: int | None = None) -> list[EvaluationTask]:
    """按文件名加载固定子集；source 可传 humaneval/mbpp/self。"""
    tasks: list[EvaluationTask] = []
    for filename in DATASET_FILES:
        if source and not filename.startswith(source):
            continue
        path = DATASET_DIR / filename
        if not path.exists():
            raise FileNotFoundError(f"评测数据缺失：{path}")
        with path.open("r", encoding="utf-8") as f:
            tasks.extend(
                EvaluationTask.model_validate_json(line)
                for line in f
                if line.strip()
            )
    if limit is not None:
        tasks = tasks[:limit]
    return tasks


def task_to_requirement(task: EvaluationTask) -> ConfirmedRequirement:
    """把数据集任务转成项目内部的需求契约。

    官方测试是唯一客观判据，因此 acceptance_criteria 直接写明“通过官方 pytest”，
    不让模型生成或修改测试，避免模型用宽松断言抬高通过率。
    """
    return ConfirmedRequirement(
        title=f"{task.source.upper()} 评测：{task.task_id}",
        function_name=task.entry_point,
        restated_requirement=(
            f"{task.prompt}\n\n"
            f"必须实现函数 `{task.entry_point}`，并保持官方测试要求的签名与行为。"
        ),
        inputs=["见题目中的函数签名"],
        outputs="返回值满足官方测试断言",
        edge_cases=["见官方测试用例"],
        constraints=["只使用 Python 标准库", "不得修改或删除官方测试"],
        acceptance_criteria=[f"通过 {task.task_id} 的官方 pytest 用例"],
        assumptions=["评测使用官方测试作为唯一判据"],
        questions=[],
    )
