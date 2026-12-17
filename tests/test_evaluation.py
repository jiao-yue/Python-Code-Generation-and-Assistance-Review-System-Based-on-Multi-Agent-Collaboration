"""消融运行器与指标聚合测试（使用确定性 FakeLLM，不访问外网）。"""

from __future__ import annotations

from evaluation.datasets import load_tasks
from evaluation.defect_eval import load_cases, select_cases
from evaluation.metrics import aggregate_runs, wilson_interval
from evaluation.runner import ExperimentRunner
from evaluation.schema import EvaluationRun
from models.chat_schemas import CodeReviewItem
from models.common import Severity


class FakeLLM:
    """可控制首轮对错、修复结果的确定性模型。"""

    offline = False

    def __init__(self, initial_correct: bool = True, fixed_correct: bool = True) -> None:
        self.initial_correct = initial_correct
        self.fixed_correct = fixed_correct
        self.fix_calls = 0

    def generate_solution(self, confirmed, knowledge_hits=None):
        if self.initial_correct:
            code = (
                "def average(numbers):\n"
                "    if not numbers:\n"
                "        return 0.0\n"
                "    return sum(numbers) / len(numbers)\n"
            )
        else:
            code = "def average(numbers):\n    return sum(numbers) / len(numbers)\n"
        return {"solution_code": code, "test_code": "from solution import average\n"}

    def fix_code(self, solution_code, test_code, items, confirmed):
        self.fix_calls += 1
        if self.fixed_correct:
            return {
                "solution_code": (
                    "def average(numbers):\n"
                    "    if not numbers:\n"
                    "        return 0.0\n"
                    "    return sum(numbers) / len(numbers)\n"
                ),
                "test_code": test_code,
            }
        return {"solution_code": solution_code, "test_code": test_code}

    def review_code_view(self, view, solution, requirement, test_code="", hits=None, criteria=None):
        if "if not numbers" in solution:
            return []
        return [
            CodeReviewItem(
                view=view,
                severity=Severity.BLOCKER,
                line_no=2,
                issue_type="空列表除零",
                description="空列表会触发 ZeroDivisionError",
                suggestion="先判断空列表",
                source="llm",
                confidence=0.95,
            )
        ]


def test_g1_does_not_fix() -> None:
    task = load_tasks(source="self", limit=1)[0]
    runner = ExperimentRunner(llm=FakeLLM(initial_correct=False), max_rounds=1)
    result = runner.run_task_group(task, "G1")
    assert result.repair_rounds == 0
    assert result.pass_at_1_after == 0.0
    assert result.status == "BEST_EFFORT"


def test_g2_fixes_with_pytest_only() -> None:
    task = load_tasks(source="self", limit=1)[0]
    llm = FakeLLM(initial_correct=False)
    runner = ExperimentRunner(llm=llm, max_rounds=1)
    result = runner.run_task_group(task, "G2")
    assert result.repair_rounds == 1
    assert result.pass_at_1_after == 1.0
    assert result.converged is True
    assert llm.fix_calls == 1


def test_g3_collects_static_and_pytest_items() -> None:
    task = load_tasks(source="self", limit=1)[0]
    llm = FakeLLM(initial_correct=False)
    runner = ExperimentRunner(llm=llm, max_rounds=1)
    result = runner.run_task_group(task, "G3")
    assert result.repair_rounds == 1
    assert result.pass_at_1_after == 1.0


def test_g4_uses_production_graph(monkeypatch) -> None:
    """G4 走主图：需求/测试注入后应完成生成→审核→测试→修复闭环。"""
    from graph import chat_graph
    from services.chat.chat_llm import ChatLLMService

    class GraphFakeLLM:
        offline = False

        def generate_solution(self, confirmed, knowledge_hits=None):
            return {
                "solution_code": (
                    "def average(numbers):\n"
                    "    return sum(numbers) / len(numbers)\n"
                ),
                "test_code": "from solution import average\n",
            }

        def review_code_view(
            self, view, solution, requirement, test_code="", hits=None, criteria=None
        ):
            if "if not numbers" in solution:
                return []
            return [
                CodeReviewItem(
                    view=view,
                    severity=Severity.BLOCKER,
                    line_no=2,
                    issue_type="空列表除零",
                    description="空列表会触发 ZeroDivisionError",
                    suggestion="先判断空列表",
                    source="llm",
                    confidence=0.95,
                )
            ]

        def fix_code(self, solution_code, test_code, items, confirmed):
            return {
                "solution_code": (
                    "def average(numbers):\n"
                    "    if not numbers:\n"
                    "        return 0.0\n"
                    "    return sum(numbers) / len(numbers)\n"
                ),
                "test_code": test_code,
            }

        build_report = staticmethod(ChatLLMService.build_report)

    monkeypatch.setattr(chat_graph, "ChatLLMService", GraphFakeLLM)
    task = load_tasks(source="self", limit=1)[0]
    runner = ExperimentRunner(llm=GraphFakeLLM(), max_rounds=2)
    result = runner.run_task_group(task, "G4")
    assert result.status == "COMPLETED"
    assert result.pass_at_1_after == 1.0
    assert result.repair_rounds >= 1
    assert result.test_code == task.test_code


def test_metrics_aggregate() -> None:
    runs = [
        EvaluationRun(
            task_id="a",
            group="G1",
            pass_at_1_before=0,
            pass_at_1_after=0,
            tests_total=2,
            tests_passed=0,
        ),
        EvaluationRun(
            task_id="b",
            group="G1",
            pass_at_1_before=1,
            pass_at_1_after=1,
            tests_total=2,
            tests_passed=2,
        ),
        EvaluationRun(
            task_id="a",
            group="G2",
            pass_at_1_before=0,
            pass_at_1_after=1,
            tests_total=2,
            tests_passed=2,
        ),
    ]
    summaries = aggregate_runs(runs)
    assert [s.group for s in summaries] == ["G1", "G2"]
    assert summaries[0].pass_at_1_after == 0.5
    assert summaries[0].test_pass_rate == 0.5
    assert summaries[1].n_tasks == 1


def test_defect_case_selection_keeps_both_classes() -> None:
    cases = load_cases()
    selected = select_cases(cases, buggy_limit=2, clean_limit=2)
    assert len(selected) == 4
    assert sum(1 for case in selected if not case.clean) == 2
    assert sum(1 for case in selected if case.clean) == 2


def test_expanded_dataset_has_110_tasks() -> None:
    """HumanEval 50 + MBPP 50 + 自建 10；扩样后文件名保持稳定。"""
    tasks = load_tasks()
    assert len(tasks) == 110
    by_source = {
        source: sum(1 for task in tasks if task.source == source)
        for source in ("humaneval", "mbpp", "self")
    }
    assert by_source == {"humaneval": 50, "mbpp": 50, "self": 10}


def test_multi_sample_metrics_use_task_level_aggregation() -> None:
    """同一题两次采样不能算成两道题；CI 必须覆盖点估计。"""
    runs: list[EvaluationRun] = []
    for sample_idx in range(2):
        for task_id, value in (("a", 1.0), ("b", 0.0)):
            runs.append(
                EvaluationRun(
                    task_id=task_id,
                    group="G1",
                    sample_idx=sample_idx,
                    pass_at_1_before=0.0,
                    pass_at_1_after=value,
                    tests_total=2,
                    tests_passed=int(value * 2),
                )
            )
    summary = aggregate_runs(runs)[0]
    assert summary.n_tasks == 2
    assert summary.n_samples == 2
    assert summary.pass_at_1_after == 0.5
    assert summary.pass_at_1_after_ci_low <= 0.5 <= summary.pass_at_1_after_ci_high
    assert summary.pass_at_1_after_ci_low >= 0.0
    assert summary.pass_at_1_after_ci_high <= 1.0


def test_wilson_interval_handles_extreme_rates() -> None:
    low, high = wilson_interval(0, 50)
    assert low == 0.0
    assert 0.0 < high < 0.1
    low, high = wilson_interval(50, 50)
    assert 0.9 < low < 1.0
    assert high == 1.0


def test_defect_set_has_50_buggy_and_50_clean() -> None:
    from evaluation.build_defect_cases import build_cases

    cases = build_cases()
    buggy = [case for case in cases if not case.clean]
    clean = [case for case in cases if case.clean]
    assert (len(buggy), len(clean)) == (50, 50)
    assert all(len(case.labels) == 1 for case in buggy)
    assert {label.category for case in buggy for label in case.labels} == {
        "logic",
        "spec",
        "security",
    }


def test_merge_results_excludes_external_failures(tmp_path) -> None:
    """API 余额/网络导致的 FAILED 不能覆盖成功结果，也不能进入汇总。"""
    from evaluation.merge_results import load_runs

    path = tmp_path / "runs.jsonl"
    failed = EvaluationRun(
        task_id="a", group="G1", sample_idx=0, status="FAILED", error="402"
    )
    success = EvaluationRun(
        task_id="a", group="G1", sample_idx=0, status="COMPLETED", pass_at_1_after=1.0
    )
    only_failed = EvaluationRun(
        task_id="b", group="G1", sample_idx=0, status="FAILED", error="402"
    )
    path.write_text(
        "\n".join(
            item.model_dump_json() for item in (failed, success, only_failed)
        )
        + "\n",
        encoding="utf-8",
    )
    runs = load_runs([path])
    assert len(runs) == 1
    assert runs[0].task_id == "a"
    assert runs[0].pass_at_1_after == 1.0
