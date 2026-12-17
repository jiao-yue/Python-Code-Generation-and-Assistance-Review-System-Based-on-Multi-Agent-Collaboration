"""G1–G5 消融实验运行器。

分组定义：
    G1：生成后直接评测（无审核、无修复）
    G2：生成 + pytest，失败后按 pytest 失败信息修复
    G3：生成 + 静态规则（Ruff/Bandit/ast）+ pytest，失败后修复
    G4：生产链路（生成 + 静态 + 三视角 LLM + pytest + 修复），关闭第四路仲裁
    G5：G4 + 第四路仲裁智能体（冲突裁决），用于验证仲裁对检出率/误报率的影响

所有分组都使用数据集官方测试作为唯一判据；测试代码在修复轮次中会被强制换回，
防止模型通过放宽测试来提高通过率。
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from config import settings
from evaluation.datasets import task_to_requirement
from evaluation.schema import EvaluationRun, EvaluationTask
from graph.chat_graph import _pytest_review_item, run_chat_pipeline
from models.chat_schemas import CodeReviewItem
from models.common import PytestResult
from services.chat.chat_llm import ChatLLMService
from services.runtime.chat_workspace import ChatWorkspace
from services.runtime.test_runner import TestRunner

GROUPS = ("G1", "G2", "G3", "G4", "G5")
GROUP_LABELS = {
    "G1": "单智能体直接生成",
    "G2": "生成 + pytest 修复",
    "G3": "生成 + 静态规则 + pytest 修复",
    "G4": "完整链路（静态 + 三视角 LLM + pytest，无仲裁）",
    "G5": "完整链路 + 第四路仲裁（多智能体裁决）",
}


class ExperimentRunner:
    """串行执行任务×分组组合；便于限流、复现与逐步观察。"""

    def __init__(
        self,
        llm: Any | None = None,
        max_rounds: int | None = None,
        keep_workspace: bool = False,
    ) -> None:
        self.llm = llm or ChatLLMService()
        self.max_rounds = max_rounds or settings.EVAL_MAX_ROUNDS
        self.keep_workspace = keep_workspace

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------
    def run_task_group(
        self,
        task: EvaluationTask,
        group: str,
        sample_idx: int = 0,
    ) -> EvaluationRun:
        """执行一道题的一个分组，返回结构化结果。"""
        if group not in GROUPS:
            raise ValueError(f"未知分组：{group}")
        if group in ("G4", "G5"):
            return self._run_g4(task, sample_idx, group=group, arbitration=(group == "G5"))
        return self._run_rule_variant(task, group, sample_idx)

    def run(
        self,
        tasks: list[EvaluationTask],
        groups: list[str] | None = None,
        sample_idx: int = 0,
    ) -> list[EvaluationRun]:
        """按任务、分组顺序执行，返回全部运行结果。"""
        selected_groups = groups or list(GROUPS)
        results: list[EvaluationRun] = []
        for task in tasks:
            for group in selected_groups:
                started = time.perf_counter()
                try:
                    result = self.run_task_group(task, group, sample_idx)
                except Exception as exc:  # 单题失败不能中断整批实验
                    result = EvaluationRun(
                        task_id=task.task_id,
                        group=group,
                        sample_idx=sample_idx,
                        status="FAILED",
                        error=f"{type(exc).__name__}: {exc}",
                        test_code=task.test_code,
                    )
                result.transcript.append(
                    {"event": "elapsed", "seconds": round(time.perf_counter() - started, 3)}
                )
                results.append(result)
        return results

    # ------------------------------------------------------------------
    # G1/G2/G3：规则变体
    # ------------------------------------------------------------------
    def _run_rule_variant(
        self, task: EvaluationTask, group: str, sample_idx: int
    ) -> EvaluationRun:
        confirmed = task_to_requirement(task)
        run_id = self._workspace_id(task.task_id, group, sample_idx)
        ws = ChatWorkspace(run_id)
        solution = ""
        test_code = task.test_code
        transcript: list[dict[str, Any]] = []
        error = ""
        try:
            # 生成阶段：只调用一次，保证 G1-G3 的差异来自审核/修复而不是采样。
            if getattr(self.llm, "offline", False):
                # 离线模式只用于验证实验骨架：生成一个签名正确但必然不满足断言的
                # 占位实现，不伪造通过率，也不把它当作论文数据。
                solution = self._offline_solution(task)
            else:
                generated = self.llm.generate_solution(confirmed, [])
                solution = generated["solution_code"]
            # 强制使用官方测试，忽略模型自己生成的测试。
            test_code = task.test_code
            before = self._evaluate(ws, solution, test_code)
            transcript.append(self._round_record(0, before, 0, "initial"))

            rounds = 0
            # G1 只生成一次，不做任何修复；G2/G3 才进入修复循环。
            while (
                group != "G1"
                and not getattr(self.llm, "offline", False)
                and not before.all_green
                and rounds < self.max_rounds
            ):
                items = self._collect_issues(ws, solution, test_code, group, before, confirmed)
                if not items:
                    break
                fixed = self.llm.fix_code(solution, test_code, items, confirmed)
                solution = fixed.get("solution_code") or solution
                test_code = task.test_code  # 永远不接受模型改写官方测试
                rounds += 1
                before = self._evaluate(ws, solution, test_code)
                transcript.append(self._round_record(rounds, before, len(items), "fix"))

            after = before
            return EvaluationRun(
                task_id=task.task_id,
                group=group,
                sample_idx=sample_idx,
                status="COMPLETED" if after.all_green else "BEST_EFFORT",
                pass_at_1_before=float(transcript[0]["all_green"]),
                pass_at_1_after=float(after.all_green),
                runnable_before=bool(transcript[0]["total"] > 0),
                runnable_after=bool(after.total > 0),
                tests_total=after.total,
                tests_passed=after.passed,
                repair_rounds=rounds,
                converged=bool(after.all_green),
                solution_code=solution,
                test_code=test_code,
                transcript=transcript,
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            return EvaluationRun(
                task_id=task.task_id,
                group=group,
                sample_idx=sample_idx,
                status="FAILED",
                error=error,
                solution_code=solution,
                test_code=test_code,
                transcript=transcript,
            )
        finally:
            if not self.keep_workspace:
                ws.cleanup()

    def _collect_issues(
        self,
        ws: ChatWorkspace,
        solution: str,
        test_code: str,
        group: str,
        pytest_result: PytestResult,
        confirmed,
    ) -> list[CodeReviewItem]:
        """按分组收集待修复问题。

        G2 只有 pytest 失败项；G3 在 pytest 前增加 Ruff/Bandit/ast 规则项。
        """
        items: list[CodeReviewItem] = []
        if group == "G3":
            ws.write_files(solution, test_code)
            items.extend(ws.run_static())
        failure = _pytest_review_item(pytest_result)
        if failure is not None:
            items.append(failure)
        return items

    # ------------------------------------------------------------------
    # G4/G5：生产图
    # ------------------------------------------------------------------
    def _run_g4(
        self,
        task: EvaluationTask,
        sample_idx: int,
        group: str = "G4",
        arbitration: bool = False,
    ) -> EvaluationRun:
        confirmed = task_to_requirement(task)
        state = run_chat_pipeline(
            mode="generate",
            raw_requirement=task.prompt,
            skip_interrupt=True,
            confirmed_override=confirmed,
            test_code_override=task.test_code,
            thread_id=f"eval_{uuid.uuid4().hex[:10]}",
            arbitration=arbitration,
        )
        versions = state.get("versions") or []
        if not versions:
            return EvaluationRun(
                task_id=task.task_id,
                group=group,
                sample_idx=sample_idx,
                status="FAILED",
                error=state.get("error") or "主图没有产生版本",
                test_code=task.test_code,
            )
        first = versions[0].pytest
        final = state.get("pytest_result") or versions[-1].pytest
        transcript = [
            {
                "round": version.round,
                "returncode": version.pytest.returncode,
                "total": version.pytest.total,
                "passed": version.pytest.passed,
                "failed": version.pytest.failed,
                "all_green": version.pytest.all_green,
                "issues": len(version.review.items) if version.review else 0,
            }
            for version in versions
        ]
        return EvaluationRun(
            task_id=task.task_id,
            group=group,
            sample_idx=sample_idx,
            status=state.get("status", "COMPLETED"),
            pass_at_1_before=float(first.all_green),
            pass_at_1_after=float(final.all_green),
            runnable_before=bool(first.total > 0),
            runnable_after=bool(final.total > 0),
            tests_total=final.total,
            tests_passed=final.passed,
            repair_rounds=int(state.get("round", 0)),
            converged=bool(final.all_green),
            error=str(state.get("error", "") or ""),
            solution_code=str(state.get("solution_code", "")),
            test_code=task.test_code,
            transcript=transcript,
        )

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------
    @staticmethod
    def _evaluate(ws: ChatWorkspace, solution: str, test_code: str) -> PytestResult:
        """写入当前版本并运行官方 pytest。"""
        ws.write_files(solution, test_code)
        return TestRunner(timeout=settings.EVAL_PYTEST_TIMEOUT).run(ws.dir)

    @staticmethod
    def _round_record(
        round_no: int, result: PytestResult, issue_count: int, kind: str
    ) -> dict[str, Any]:
        """把一轮结果压成可 JSON 化的简要记录。"""
        return {
            "round": round_no,
            "kind": kind,
            "returncode": result.returncode,
            "total": result.total,
            "passed": result.passed,
            "failed": result.failed,
            "all_green": result.all_green,
            "issues": issue_count,
        }

    @staticmethod
    def _workspace_id(task_id: str, group: str, sample_idx: int) -> str:
        """把 task_id 转成安全目录名，避免 / 和空格进入路径。"""
        safe_task = re.sub(r"[^A-Za-z0-9_.-]+", "_", task_id)[:50]
        return f"eval_{safe_task}_{group}_{sample_idx}_{uuid.uuid4().hex[:6]}"

    @staticmethod
    def _offline_solution(task: EvaluationTask) -> str:
        """离线 dry-run 的占位实现：只保证签名合法，不保证通过官方测试。"""
        return (
            f"def {task.entry_point}(*args, **kwargs):\n"
            "    \"\"\"离线占位实现，仅用于验证实验链路。\"\"\"\n"
            "    return None\n"
        )
