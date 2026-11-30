"""消融指标聚合与 CSV/Markdown 报告。

多样本口径（论文可直接引用的统计方式）：
- 先按 (分组, 任务) 聚合多次采样，得到每道题的通过概率；
- 组指标再对题目求均值（宏平均），避免测试数不同的题目权重失衡；
- 95% CI 用任务级 bootstrap（2000 次、固定种子），把“抽到哪些题目”的不确定性纳入；
- run_std 为各采样批次之间的标准差，反映 LLM 输出的随机性。
"""

from __future__ import annotations

import csv
import json
import math
import random
import statistics
from pathlib import Path

from evaluation.runner import GROUPS
from evaluation.schema import EvaluationRun, GroupSummary, SourceSummary

BOOTSTRAP_ITERS = 2000
BOOTSTRAP_SEED = 20261129


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _pstd(values: list[float]) -> float:
    """总体标准差；单样本时返回 0，避免报告出现 NaN。"""
    return statistics.pstdev(values) if len(values) > 1 else 0.0


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """二项比例的 Wilson 95% 置信区间，适合样本量不大或比例接近 0/1 的评测。

    与正态近似相比，Wilson 区间在 50 个样本、召回率很高/很低时不会越界，
    论文里报告小规模缺陷集的 Recall/FPR 更稳妥。
    """
    if n <= 0:
        return 0.0, 0.0
    p = successes / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return max(0.0, center - half), min(1.0, center + half)


def _bootstrap_ci(values: list[float], iters: int = BOOTSTRAP_ITERS) -> tuple[float, float]:
    """任务级 bootstrap 的 95% 置信区间（百分位法）。

    小白理解：把题目当成“抽样样本”，有放回地反复抽同样多的题、每次算一个均值，
    重复 2000 次后取第 2.5% 和第 97.5% 分位，就是均值可能落到的范围。
    """
    if not values:
        return 0.0, 0.0
    if len(values) == 1:
        return values[0], values[0]
    rng = random.Random(BOOTSTRAP_SEED)
    n = len(values)
    means: list[float] = []
    for _ in range(iters):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    low = means[int(0.025 * iters)]
    high = means[min(iters - 1, int(0.975 * iters))]
    return low, high


def _per_task_values(runs: list[EvaluationRun], getter) -> list[float]:
    """先把同一题的多轮采样取均值，再返回每道题一个值。"""
    per_task: dict[str, list[float]] = {}
    for run in runs:
        per_task.setdefault(run.task_id, []).append(float(getter(run)))
    return [_mean(values) for values in per_task.values()]


def _run_std(runs: list[EvaluationRun], getter) -> float:
    """各采样批次之间的标准差；只有一次采样时为 0。"""
    per_sample: dict[int, list[float]] = {}
    for run in runs:
        per_sample.setdefault(run.sample_idx, []).append(float(getter(run)))
    if len(per_sample) <= 1:
        return 0.0
    return _pstd([_mean(values) for values in per_sample.values()])


def _test_pass(run: EvaluationRun) -> float:
    return run.tests_passed / run.tests_total if run.tests_total else 0.0


def _summary_from_runs(group: str, runs: list[EvaluationRun]) -> GroupSummary:
    before_values = _per_task_values(runs, lambda run: run.pass_at_1_before)
    after_values = _per_task_values(runs, lambda run: run.pass_at_1_after)
    converged_values = _per_task_values(runs, lambda run: float(run.converged))
    runnable_values = _per_task_values(runs, lambda run: float(run.runnable_after))
    test_values = _per_task_values(runs, _test_pass)
    round_values = _per_task_values(runs, lambda run: float(run.repair_rounds))
    ci_low, ci_high = _bootstrap_ci(after_values)
    conv_low, conv_high = _bootstrap_ci(converged_values)
    n_samples = max(
        (sum(1 for run in runs if run.task_id == task_id) for task_id in {r.task_id for r in runs}),
        default=1,
    )
    return GroupSummary(
        group=group,
        n_tasks=len(after_values),
        pass_at_1_before=round(_mean(before_values), 4),
        pass_at_1_after=round(_mean(after_values), 4),
        runnable_rate=round(_mean(runnable_values), 4),
        test_pass_rate=round(_mean(test_values), 4),
        avg_repair_rounds=round(_mean(round_values), 4),
        convergence_rate=round(_mean(converged_values), 4),
        n_samples=n_samples,
        run_std=round(_run_std(runs, lambda run: run.pass_at_1_after), 4),
        pass_at_1_after_ci_low=round(ci_low, 4),
        pass_at_1_after_ci_high=round(ci_high, 4),
        convergence_ci_low=round(conv_low, 4),
        convergence_ci_high=round(conv_high, 4),
    )


def aggregate_runs(runs: list[EvaluationRun]) -> list[GroupSummary]:
    """按分组聚合；缺失分组不生成空行，避免报告出现无意义 0。"""
    summaries: list[GroupSummary] = []
    for group in GROUPS:
        group_runs = [run for run in runs if run.group == group]
        if group_runs:
            summaries.append(_summary_from_runs(group, group_runs))
    return summaries


def aggregate_by_source(runs: list[EvaluationRun]) -> list[SourceSummary]:
    """按“分组 × 任务来源”拆分，便于比较 HumanEval / MBPP / 自建题。"""
    rows: list[SourceSummary] = []
    for group in GROUPS:
        group_runs = [run for run in runs if run.group == group]
        if not group_runs:
            continue
        sources = sorted({run.task_id.split("/", 1)[0] for run in group_runs})
        for source in sources:
            source_runs = [run for run in group_runs if run.task_id.startswith(f"{source}/")]
            if not source_runs:
                continue
            before = _per_task_values(source_runs, lambda run: run.pass_at_1_before)
            after = _per_task_values(source_runs, lambda run: run.pass_at_1_after)
            ci_low, ci_high = _bootstrap_ci(after)
            rows.append(
                SourceSummary(
                    group=group,
                    source=source,
                    n_tasks=len(after),
                    pass_at_1_before=round(_mean(before), 4),
                    pass_at_1_after=round(_mean(after), 4),
                    pass_at_1_after_ci_low=round(ci_low, 4),
                    pass_at_1_after_ci_high=round(ci_high, 4),
                )
            )
    return rows


def write_summary_csv(summaries: list[GroupSummary], path: Path) -> None:
    """写出汇总 CSV；保留旧列顺序，新增列追加在后面。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "group",
                "n_tasks",
                "pass_at_1_before",
                "pass_at_1_after",
                "pass_at_1_delta",
                "runnable_rate",
                "test_pass_rate",
                "avg_repair_rounds",
                "convergence_rate",
                "n_samples",
                "pass_at_1_after_ci_low",
                "pass_at_1_after_ci_high",
                "convergence_ci_low",
                "convergence_ci_high",
                "run_std",
            ]
        )
        for item in summaries:
            writer.writerow(
                [
                    item.group,
                    item.n_tasks,
                    f"{item.pass_at_1_before:.4f}",
                    f"{item.pass_at_1_after:.4f}",
                    f"{item.pass_at_1_after - item.pass_at_1_before:.4f}",
                    f"{item.runnable_rate:.4f}",
                    f"{item.test_pass_rate:.4f}",
                    f"{item.avg_repair_rounds:.4f}",
                    f"{item.convergence_rate:.4f}",
                    item.n_samples,
                    f"{item.pass_at_1_after_ci_low:.4f}",
                    f"{item.pass_at_1_after_ci_high:.4f}",
                    f"{item.convergence_ci_low:.4f}",
                    f"{item.convergence_ci_high:.4f}",
                    f"{item.run_std:.4f}",
                ]
            )


def write_source_csv(rows: list[SourceSummary], path: Path) -> None:
    """写出分来源汇总，供论文按基准分别报告。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "group",
                "source",
                "n_tasks",
                "pass_at_1_before",
                "pass_at_1_after",
                "pass_at_1_after_ci_low",
                "pass_at_1_after_ci_high",
            ]
        )
        for item in rows:
            writer.writerow(
                [
                    item.group,
                    item.source,
                    item.n_tasks,
                    f"{item.pass_at_1_before:.4f}",
                    f"{item.pass_at_1_after:.4f}",
                    f"{item.pass_at_1_after_ci_low:.4f}",
                    f"{item.pass_at_1_after_ci_high:.4f}",
                ]
            )


def write_detail_csv(runs: list[EvaluationRun], path: Path) -> None:
    """写出逐题明细，便于复核某道题为什么失败。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "task_id",
        "group",
        "sample_idx",
        "status",
        "pass_at_1_before",
        "pass_at_1_after",
        "runnable_before",
        "runnable_after",
        "tests_total",
        "tests_passed",
        "repair_rounds",
        "converged",
        "error",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for run in runs:
            row = {field: getattr(run, field) for field in fields}
            writer.writerow(row)


def write_runs_jsonl(runs: list[EvaluationRun], path: Path) -> None:
    """保存原始明细（含代码/transcript），用于后续复查或重新聚合。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for run in runs:
            f.write(run.model_dump_json() + "\n")


def to_markdown(summaries: list[GroupSummary], title: str = "消融实验结果") -> str:
    """生成可直接贴入论文/README 的 Markdown 表格。"""
    lines = [f"# {title}\n"]
    lines.append(
        "| 分组 | 任务数 | 采样数 | Pass@1（前） | Pass@1（后） [95% CI] | 提升 | "
        "可运行率 | 测试通过率 | 平均修复轮次 | 收敛率 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for item in summaries:
        delta = item.pass_at_1_after - item.pass_at_1_before
        lines.append(
            f"| {item.group} | {item.n_tasks} | {item.n_samples} | "
            f"{item.pass_at_1_before:.4f} | {item.pass_at_1_after:.4f} "
            f"[{item.pass_at_1_after_ci_low:.4f}, {item.pass_at_1_after_ci_high:.4f}] | "
            f"{delta:+.4f} | {item.runnable_rate:.4f} | {item.test_pass_rate:.4f} | "
            f"{item.avg_repair_rounds:.4f} | {item.convergence_rate:.4f} |"
        )
    lines.append(
        "\n> 指标口径：Pass@1 先按题聚合多次采样，再对题目求均值；"
        "95% CI 为任务级 bootstrap（2000 次，固定种子）；"
        "可运行率为 pytest 能收集并执行用例的任务比例；"
        "测试通过率为任务内用例通过率的宏平均；收敛率为最终全部通过的任务比例。"
    )
    return "\n".join(lines) + "\n"


def to_source_markdown(rows: list[SourceSummary], title: str = "分来源结果") -> str:
    """按数据集来源拆分的结果表。"""
    lines = [f"# {title}\n"]
    lines.append(
        "| 分组 | 来源 | 任务数 | Pass@1（前） | Pass@1（后） [95% CI] |"
    )
    lines.append("| --- | --- | --- | --- | --- |")
    lines.extend(
        f"| {item.group} | {item.source} | {item.n_tasks} | "
        f"{item.pass_at_1_before:.4f} | {item.pass_at_1_after:.4f} "
        f"[{item.pass_at_1_after_ci_low:.4f}, {item.pass_at_1_after_ci_high:.4f}] |"
        for item in rows
    )
    return "\n".join(lines) + "\n"


def dump_summary_json(summaries: list[GroupSummary], path: Path) -> None:
    """把汇总同时写成 JSON，便于接口或前端读取。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([item.model_dump() for item in summaries], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
