"""缺陷检出率（Recall）与误报率（FPR）评测。

匹配口径：
- 一个缺陷标签被视为检出，当且仅当存在一条问题，视角相同且行号相差不超过 1；
- clean 用例只要出现一条“阻断/主要”问题就计为误报，纯次要风格问题不计入 FPR，
  避免把“缺少 docstring”这类可讨论的风格建议当成安全误报。

多样本口径：
- 每个用例可重复审查 N 次；先算“该用例在多少次里被检出”的概率，再取多数票；
- Recall/FPR 用用例级 Wilson 95% 区间，样本量 50 时比正态近似更稳；
- 同时按 spec/security/logic 分视角报告召回率，避免“三路审查只测逻辑缺陷”。
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from config import settings
from evaluation.build_defect_cases import OUTPUT
from evaluation.metrics import wilson_interval
from evaluation.schema import DefectCase, DefectMetrics
from graph.chat_graph import _dedupe_review_items
from services.chat.chat_llm import ChatLLMService
from services.runtime.chat_workspace import ChatWorkspace

MODES = ("rules", "llm", "combined")
# single：单次 review_code；views：三视角并行；arbitration：三视角 + 第四路仲裁
REVIEW_MODES = ("single", "views", "arbitration")


def load_cases(path: Path = OUTPUT, limit: int | None = None) -> list[DefectCase]:
    with path.open("r", encoding="utf-8") as f:
        cases = [DefectCase.model_validate_json(line) for line in f if line.strip()]
    return cases[:limit] if limit else cases


def select_cases(
    cases: list[DefectCase],
    buggy_limit: int | None = None,
    clean_limit: int | None = None,
) -> list[DefectCase]:
    """按 buggy/clean 分别截取，保证 dry-run 也能同时看到 Recall 和 FPR。"""
    buggy = [case for case in cases if not case.clean]
    clean = [case for case in cases if case.clean]
    return buggy[:buggy_limit] + clean[:clean_limit]


def _label_hit(label: Any, items: list[Any]) -> bool:
    """单条缺陷标签是否被检出：视角一致且行号 ±1。"""
    return any(
        item.view == label.category
        and item.line_no is not None
        and abs(int(item.line_no) - label.line) <= 1
        for item in items
    )


def _has_significant_issue(items: list[Any]) -> bool:
    """clean 用例只统计阻断/主要问题，避免风格建议抬高误报。"""
    return any(str(item.severity) in ("阻断", "主要") for item in items)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _majority(probabilities: list[float]) -> bool:
    """多数票判定：多次采样中至少一半检出，视为稳定检出。"""
    return bool(probabilities) and _mean(probabilities) >= 0.5


def _review_semantic(
    service: Any, code: str, requirement: str, review_mode: str
) -> list[Any]:
    """按指定语义审查模式返回 LLM 问题列表。

    三视角模式与生产图保持一致；arbitration 模式下若三路结果存在冲突，
    再调用第四路仲裁。任一视角失败时保留其它视角结果，全部失败才回退单次调用。
    """
    if review_mode == "single" or not hasattr(service, "review_code_view"):
        return service.review_code(code, requirement, "", None, None).items

    items: list[Any] = []
    errors: list[str] = []
    views = ("spec", "security", "logic")

    def _one(view: str) -> list[Any]:
        try:
            return service.review_code_view(view, code, requirement, "", None, None)
        except Exception as exc:  # 单视角失败不丢其它视角
            errors.append(f"{view}: {exc}")
            return []

    workers = max(1, min(3, settings.REVIEW_MAX_WORKERS))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="defect_review") as pool:
        futures = [pool.submit(_one, view) for view in views]
        for future in futures:
            items += future.result()
    if errors:
        print(f"[defect] 部分视角失败：{errors}")
    if not items:
        return service.review_code(code, requirement, "", None, None).items
    if review_mode == "arbitration":
        items, _ = service.arbitrate_review(
            items, code, requirement, settings.REVIEW_ARBITRATION_MAX_GROUPS
        )
    return items


def evaluate_defects(
    cases: list[DefectCase],
    llm: Any | None = None,
    keep_workspace: bool = False,
    progress: bool = True,
    samples: int = 1,
    review_mode: str = "arbitration",
) -> list[DefectMetrics]:
    """分别评估规则、LLM、联合审查三种模式。

    review_mode 控制 LLM 部分：single / views / arbitration，
    便于在缺陷集上直接做“有/无仲裁”的 FPR 消融。
    """
    if review_mode not in REVIEW_MODES:
        raise ValueError(f"未知审查模式：{review_mode}，可选 {REVIEW_MODES}")
    service = llm or ChatLLMService()
    samples = max(1, samples)
    records: dict[str, dict[str, dict[str, list]]] = {}

    for index, case in enumerate(cases, start=1):
        ws = ChatWorkspace(f"defect_{index:03d}")
        record = {
            mode: {"labels": [], "significant": [], "issues": []} for mode in MODES
        }
        try:
            for _sample in range(samples):
                ws.write_files(case.code, "")
                rule_items = ws.run_static()
                if getattr(service, "offline", False):
                    llm_items = []
                else:
                    llm_items = _review_semantic(
                        service, case.code, case.requirement, review_mode
                    )
                combined = _dedupe_review_items(rule_items + llm_items)
                for mode, items in (
                    ("rules", rule_items),
                    ("llm", llm_items),
                    ("combined", combined),
                ):
                    record[mode]["labels"].append(
                        [_label_hit(label, items) for label in case.labels]
                    )
                    record[mode]["significant"].append(_has_significant_issue(items))
                    record[mode]["issues"].append(len(items))
        finally:
            if not keep_workspace:
                ws.cleanup()

        records[case.case_id] = record
        if progress:
            issues = {mode: record[mode]["issues"][-1] for mode in MODES}
            print(
                f"[{index:03d}/{len(cases)}] {case.case_id}: "
                f"issues rules={issues['rules']} llm={issues['llm']} "
                f"combined={issues['combined']}"
            )

    buggy_cases = [case for case in cases if not case.clean]
    clean_cases = [case for case in cases if case.clean]
    metrics: list[DefectMetrics] = []

    for mode in MODES:
        true_positive = 0
        false_positive = 0
        category_probabilities: dict[str, list[float]] = defaultdict(list)
        per_sample_recall: list[float] = []
        per_sample_fpr: list[float] = []

        for case in buggy_cases:
            rec = records[case.case_id][mode]["labels"]
            # 每条标签在多次采样中的检出概率；用例概率取标签平均。
            label_probs = [
                _mean([1.0 if rec[sample][i] else 0.0 for sample in range(samples)])
                for i in range(len(case.labels))
            ]
            if _majority(label_probs):
                true_positive += 1
            for label, probability in zip(case.labels, label_probs, strict=True):
                category_probabilities[label.category].append(probability)

        for case in clean_cases:
            significant = records[case.case_id][mode]["significant"]
            probabilities = [1.0 if flag else 0.0 for flag in significant]
            if _majority(probabilities):
                false_positive += 1

        # 各采样批次单独计算的 Recall/FPR，用于报告随机性带来的波动。
        for sample in range(samples):
            hits = sum(
                1
                for case in buggy_cases
                for i, _label in enumerate(case.labels)
                if records[case.case_id][mode]["labels"][sample][i]
            )
            total_labels = sum(len(case.labels) for case in buggy_cases)
            per_sample_recall.append(hits / total_labels if total_labels else 0.0)
            clean_fp = sum(
                1
                for case in clean_cases
                if records[case.case_id][mode]["significant"][sample]
            )
            per_sample_fpr.append(clean_fp / len(clean_cases) if clean_cases else 0.0)

        n_buggy = len(buggy_cases)
        n_clean = len(clean_cases)
        recall = true_positive / n_buggy if n_buggy else 0.0
        fpr = false_positive / n_clean if n_clean else 0.0
        recall_ci = wilson_interval(true_positive, n_buggy)
        fpr_ci = wilson_interval(false_positive, n_clean)
        metrics.append(
            DefectMetrics(
                mode=mode,
                n_buggy=n_buggy,
                n_clean=n_clean,
                true_positive=true_positive,
                false_negative=n_buggy - true_positive,
                false_positive=false_positive,
                true_negative=n_clean - false_positive,
                recall=round(recall, 4),
                false_positive_rate=round(fpr, 4),
                samples=samples,
                recall_ci_low=round(recall_ci[0], 4),
                recall_ci_high=round(recall_ci[1], 4),
                fpr_ci_low=round(fpr_ci[0], 4),
                fpr_ci_high=round(fpr_ci[1], 4),
                category_recall={
                    category: round(_mean(probabilities), 4)
                    for category, probabilities in sorted(category_probabilities.items())
                },
                run_recall_std=round(statistics.pstdev(per_sample_recall), 4)
                if len(per_sample_recall) > 1
                else 0.0,
                run_fpr_std=round(statistics.pstdev(per_sample_fpr), 4)
                if len(per_sample_fpr) > 1
                else 0.0,
            )
        )
    return metrics


def to_markdown(metrics: list[DefectMetrics], title: str = "缺陷检出率与误报率") -> str:
    lines = [f"# {title}\n"]
    lines.append(
        "| 审查模式 | 采样数 | Buggy | Clean | 真阳性 | 漏检 | 误报 | 真阴性 | "
        "Recall [95% CI] | FPR [95% CI] | logic | spec | security |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for item in metrics:
        categories = item.category_recall
        lines.append(
            f"| {item.mode} | {item.samples} | {item.n_buggy} | {item.n_clean} | "
            f"{item.true_positive} | {item.false_negative} | {item.false_positive} | "
            f"{item.true_negative} | {item.recall:.4f} "
            f"[{item.recall_ci_low:.4f}, {item.recall_ci_high:.4f}] | "
            f"{item.false_positive_rate:.4f} "
            f"[{item.fpr_ci_low:.4f}, {item.fpr_ci_high:.4f}] | "
            f"{categories.get('logic', 0.0):.4f} | {categories.get('spec', 0.0):.4f} | "
            f"{categories.get('security', 0.0):.4f} |"
        )
    lines.append(
        "\n> 口径：行号 ±1 且视角一致才算检出；clean 用例仅把阻断/主要问题计为误报；"
        "Recall/FPR 为用例级多数票后计算的 Wilson 95% 区间；"
        "分视角列为该视角标签在多次采样中的平均检出概率。"
    )
    return "\n".join(lines) + "\n"


def write_metrics_json(metrics: list[DefectMetrics], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([item.model_dump() for item in metrics], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def write_metrics_csv(metrics: list[DefectMetrics], path: Path) -> None:
    """扁平 CSV，方便直接粘到论文表格或二次绘图。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "mode,samples,n_buggy,n_clean,true_positive,false_negative,false_positive,"
        "true_negative,recall,recall_ci_low,recall_ci_high,false_positive_rate,"
        "fpr_ci_low,fpr_ci_high,logic_recall,spec_recall,security_recall,"
        "run_recall_std,run_fpr_std\n"
    )
    rows = []
    for m in metrics:
        categories = m.category_recall
        rows.append(
            f"{m.mode},{m.samples},{m.n_buggy},{m.n_clean},{m.true_positive},"
            f"{m.false_negative},{m.false_positive},{m.true_negative},{m.recall:.4f},"
            f"{m.recall_ci_low:.4f},{m.recall_ci_high:.4f},{m.false_positive_rate:.4f},"
            f"{m.fpr_ci_low:.4f},{m.fpr_ci_high:.4f},{categories.get('logic', 0.0):.4f},"
            f"{categories.get('spec', 0.0):.4f},{categories.get('security', 0.0):.4f},"
            f"{m.run_recall_std:.4f},{m.run_fpr_std:.4f}"
        )
    path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
