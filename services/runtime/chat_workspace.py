"""
ChatWorkspace：新链路的临时工程与静态检查/测试执行器。

职责：
1. 在 storage/generated 下为每次运行建立独立目录，写入 solution.py 与 test_solution.py；
2. 运行 Ruff / Bandit / ast 三个静态工具，并把 ToolFinding 转成统一的 CodeReviewItem；
3. 运行 pytest，返回结构化 PytestResult。

把“文件落盘 + 工具调用 + 结果转换”集中在这里，能让 LangGraph 节点保持简洁。
"""

from __future__ import annotations

import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from config import settings
from models.chat_schemas import CodeReviewItem, ProjectFile
from models.common import PytestResult, Severity, ToolFinding
from services.review.static_analysis.ast_runner import run_ast
from services.review.static_analysis.bandit_runner import run_bandit
from services.review.static_analysis.ruff_runner import run_ruff
from services.runtime.project_runner import ProjectRunner
from services.runtime.test_runner import TestRunner


class ChatWorkspace:
    """临时工程目录管理 + 静态检查 + 测试。"""

    def __init__(self, run_id: str) -> None:
        """按运行 ID 建立独立目录。"""
        self.run_id = run_id
        # storage/generated/chat_<run_id>，保证不同运行互不干扰
        self.dir: Path = settings.GENERATED_DIR / f"chat_{run_id}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.solution_path = self.dir / "solution.py"
        self.test_path = self.dir / "test_solution.py"

    def write_files(self, solution_code: str, test_code: str = "") -> None:
        """兼容原单文件链路：写 solution.py 与 test_solution.py。"""
        self.write_project(
            [ProjectFile(path="solution.py", content=solution_code, language="python")],
            test_code=test_code,
        )

    def write_project(
        self,
        files: list[ProjectFile],
        test_code: str = "",
        test_path: str = "test_solution.py",
    ) -> None:
        """把多文件项目写入独立目录，并阻止绝对路径与 ../ 越界。

        同一轮修复会复用 run_id 目录；每次写入前清空目录，避免上一轮的类文件、
        旧测试或旧资源残留，导致编译/测试误判。
        """
        self._reset_dir()
        seen: set[str] = set()
        for item in files:
            relative = self._safe_relative(item.path)
            # 同名文件只写一次。模型偶尔会把同一个路径返回两遍，
            # 直接覆盖会让后一份内容悄悄生效，这里选择“先出现的为准”，
            # 防止结果不可预测。
            if relative in seen:
                continue
            seen.add(relative)
            target = self.dir / relative
            # parents=True 兼容 src/main/java/App.java 这种多级目录。
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(item.content, encoding="utf-8")

        if test_code.strip():
            target = self.dir / self._safe_relative(test_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(test_code, encoding="utf-8")

    def _reset_dir(self) -> None:
        """清空本次运行目录后重建，保留目录本身供后续工具使用。"""
        # 修复轮次会复用同一个 run_id；如果不清空，上一轮的 .class / 旧测试
        # 可能残留，导致这一轮“看起来通过了”，其实是旧文件在起作用。
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _safe_relative(path: str) -> str:
        """校验项目内相对路径，拒绝绝对路径、盘符和 .. 越界。"""
        # 统一把反斜杠转成 /，这样 Windows 路径和模型输出的路径都能按同一套规则判断。
        raw = (path or "").replace("\\", "/").strip()
        if not raw:
            raise ValueError("项目文件路径不能为空")
        candidate = Path(raw)
        # is_absolute() 拦 /etc/passwd、C:\\Windows 这类绝对路径；
        # drive 拦 C:/... 这种带盘符的写法；parts 里出现 .. 则拦目录穿越。
        if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
            raise ValueError(f"非法项目文件路径：{path}")
        if candidate.name in {"", ".", ".."}:
            raise ValueError(f"非法项目文件路径：{path}")
        # as_posix() 保证写回时统一用 /，压缩包里的目录结构也更规范。
        return candidate.as_posix()

    def run_static(self) -> list[CodeReviewItem]:
        """运行 Ruff/Bandit/ast，并把工具发现统一转成 CodeReviewItem。

        Ruff/Bandit/ast 都是独立子进程，默认用线程池并行执行；关闭
        REVIEW_PARALLEL 时退回顺序执行，便于排查工具之间的资源竞争。
        """
        # 非 Python 项目没有 Ruff/Bandit/ast 可分析的输入，直接返回空，
        # 由多语言编译检查和 LLM 审查负责。
        if not any(self.dir.rglob("*.py")):
            return []
        tasks = [
            ("Ruff", run_ruff),
            ("Bandit", run_bandit),
            ("ast", run_ast),
        ]
        tool_findings: list[ToolFinding] = []

        def _run_one(name: str, runner) -> list[ToolFinding]:
            """单个工具失败只记录日志，不拖垮其他两个工具。"""
            try:
                return runner(self.dir)
            except Exception as exc:  # 工具异常是外部进程问题，不应中断审核链
                print(f"[ChatWorkspace] {name} 失败：{exc}")
                return []

        if settings.REVIEW_PARALLEL:
            workers = max(1, min(len(tasks), settings.REVIEW_MAX_WORKERS))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="static") as pool:
                futures = [pool.submit(_run_one, name, runner) for name, runner in tasks]
                for future in futures:
                    tool_findings += future.result()
        else:
            for name, runner in tasks:
                tool_findings += _run_one(name, runner)
        return [self._to_review_item(f) for f in tool_findings]

    def run_pytest(self) -> PytestResult:
        """兼容原链路：在工程目录运行 pytest。"""
        if not self.test_path.exists():
            return PytestResult(
                returncode=0, all_green=False, traceback="未提供测试代码，跳过 pytest。"
            )
        return TestRunner().run(self.dir)

    def run_project(self, language: str, test_code: str = "") -> PytestResult:
        """按语言执行项目级检查（pytest / javac / gcc / HTML 静态检查）。"""
        return ProjectRunner(timeout=max(settings.PYTEST_TIMEOUT, 30)).run(
            self.dir, language, test_code
        )

    def cleanup(self) -> None:
        """删除整个临时工程目录（保留结果由上层在内存中持有）。"""
        shutil.rmtree(self.dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 工具发现 → 审核问题项
    # ------------------------------------------------------------------
    @staticmethod
    def _to_review_item(f: ToolFinding) -> CodeReviewItem:
        """把静态工具的 ToolFinding 转成 CodeReviewItem，并推断审核视角。"""
        if f.tool == "Ruff":
            view = "spec"
        elif f.tool == "Bandit":
            view = "security"
        else:  # ast：危险调用偏安全，其余偏逻辑
            view = "security" if f.severity == Severity.BLOCKER else "logic"
        return CodeReviewItem(
            view=view,
            severity=f.severity,
            line_no=f.line_no,
            file_path=f.file_path or "solution.py",
            issue_type=f.message[:40],
            description=f.message,
            suggestion="",
            rule_code=f.rule_code,
            source="tool",
        )
