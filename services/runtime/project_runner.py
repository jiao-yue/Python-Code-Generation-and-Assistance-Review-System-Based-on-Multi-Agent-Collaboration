"""多语言项目检查器。

Python 走 pytest/compileall；Java 走 javac 并运行无标准输入的入口；C 走 gcc 编译链接
并运行无标准输入的程序；HTML 检查结构、本地资源引用，并对独立 JS 文件执行 node --check。
所有检查都在生成项目的临时目录内执行，不访问网络，不启动需要标准输入的交互式程序。
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

from models.common import PytestResult
from services.runtime.test_runner import TestRunner


def _candidate_patterns(name: str) -> list[str]:
    """返回 Windows 上常见安装目录的候选路径，避免服务进程 PATH 缺失时误报未安装。"""
    if os.name != "nt":
        return []
    patterns = {
        "javac": [
            r"C:\Program Files\Java\jdk*\bin\javac.exe",
            r"C:\Program Files\Eclipse Adoptium\jdk*\bin\javac.exe",
            r"C:\Program Files\Microsoft\jdk*\bin\javac.exe",
            r"C:\Program Files\BellSoft\LibericaJDK*\bin\javac.exe",
            r"C:\Program Files\Amazon Corretto\jdk*\bin\javac.exe",
        ],
        "java": [
            r"C:\Program Files\Java\jdk*\bin\java.exe",
            r"C:\Program Files\Eclipse Adoptium\jdk*\bin\java.exe",
            r"C:\Program Files\Microsoft\jdk*\bin\java.exe",
            r"C:\Program Files\BellSoft\LibericaJDK*\bin\java.exe",
            r"C:\Program Files\Amazon Corretto\jdk*\bin\java.exe",
        ],
        "gcc": [
            r"C:\Program Files\mingw64\bin\gcc.exe",
            r"C:\msys64\mingw64\bin\gcc.exe",
            r"C:\MinGW\bin\gcc.exe",
            r"C:\TDM-GCC-64\bin\gcc.exe",
            r"C:\Program Files\mingw-w64\*\bin\gcc.exe",
            r"C:\Program Files (x86)\mingw-w64\*\bin\gcc.exe",
        ],
        "node": [
            r"C:\Program Files\nodejs\node.exe",
            r"C:\Program Files (x86)\nodejs\node.exe",
        ],
    }
    return patterns.get(name, [])


def resolve_tool(name: str) -> str | None:
    """先查 PATH，再查常见安装目录；返回可执行文件的绝对路径。"""
    found = shutil.which(name)
    if found:
        return found
    if name == "java":
        javac = resolve_tool("javac")
        if javac:
            candidate = Path(javac).with_name("java.exe")
            if candidate.exists():
                return str(candidate)
    for pattern in _candidate_patterns(name):
        matches = sorted(glob.glob(pattern), reverse=True)
        for match in matches:
            if Path(match).is_file():
                return match
    return None


class _TagChecker(HTMLParser):
    """容错检查 HTML 标签闭合；忽略浏览器允许省略结束标签的元素。"""

    VOID = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "video",
    }
    OPTIONAL_END = {"li", "p", "td", "th", "tr", "option", "thead", "tbody", "tfoot"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        tag = tag.lower()
        if tag in self.VOID:
            return
        self.stack.append((tag, self.getpos()[0]))

    def handle_startendtag(self, tag: str, attrs) -> None:  # noqa: ANN001
        return

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.VOID:
            return
        if not self.stack:
            self.errors.append(f"第 {self.getpos()[0]} 行出现多余结束标签 </{tag}>")
            return
        # 允许 <li> 等可省略结束标签的元素被父标签隐式关闭
        while self.stack and self.stack[-1][0] != tag:
            open_tag, line = self.stack[-1]
            if open_tag in self.OPTIONAL_END:
                self.stack.pop()
                continue
            self.errors.append(f"第 {line} 行 <{open_tag}> 未闭合")
            self.stack.pop()
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()


class ProjectRunner:
    """按语言执行编译/语法/测试检查，统一返回 PytestResult。"""

    def __init__(self, timeout: int = 60) -> None:
        self.timeout = timeout

    def run(self, project_dir: str | Path, language: str, test_code: str = "") -> PytestResult:
        # 统一入口：不管哪种语言，最后都返回同一个 PytestResult 结构，
        # 这样图节点和前端评分卡不需要为每种语言写一套结果处理逻辑。
        project = Path(project_dir)
        started = time.perf_counter()
        if language == "java":
            result = self._run_java(project)
        elif language == "c":
            result = self._run_c(project)
        elif language == "html":
            result = self._run_html(project)
        else:
            result = self._run_python(project, test_code)
        # duration 记录真实检查耗时，用于前端“耗时 x 秒”展示。
        result.duration = round(time.perf_counter() - started, 3)
        return result

    # ------------------------------------------------------------------
    # Python
    # ------------------------------------------------------------------
    def _run_python(self, project: Path, test_code: str) -> PytestResult:
        # 有测试就优先跑 pytest；没有测试时至少做 compileall 语法编译，
        # 避免“代码有语法错误但因为没有测试而显示通过”。
        test_files = list(project.rglob("test_*.py"))
        if test_code.strip() or test_files:
            return TestRunner(timeout=self.timeout).run(project)
        proc = self._exec([sys.executable, "-m", "compileall", "-q", str(project)], project)
        if proc.returncode == 0:
            return PytestResult(
                returncode=0,
                total=1,
                passed=1,
                failed=0,
                traceback="已通过 Python 语法编译检查（项目未附带 pytest 用例）。",
                all_green=True,
            )
        return self._failed(proc, "Python 语法检查未通过")

    # ------------------------------------------------------------------
    # Java
    # ------------------------------------------------------------------
    def _run_java(self, project: Path) -> PytestResult:
        # 先找 javac。服务进程的 PATH 可能和用户终端不一样，所以 resolve_tool
        # 会额外去常见 JDK 安装目录找，找不到才明确返回“跳过”。
        javac = resolve_tool("javac")
        if javac is None:
            return self._skipped("当前环境未安装 javac，已跳过 Java 编译检查。")
        # rglob 会递归读出所有 .java；relative_to 把绝对路径转成项目内相对路径，
        # 交给 javac 时不依赖当前工作目录。
        sources = sorted(str(path.relative_to(project)) for path in project.rglob("*.java"))
        if not sources:
            return self._failed_text("项目中没有 .java 源文件")
        # 所有 .class 统一输出到 build/，避免污染源码目录，也方便后面 -cp build 运行。
        build = project / "build"
        build.mkdir(exist_ok=True)
        proc = self._exec(
            [javac, "-encoding", "UTF-8", "-d", "build", *sources],
            project,
        )
        if proc.returncode != 0:
            return self._failed(proc, "Java 编译未通过")

        # 只有“唯一入口类且不读标准输入”时才自动运行；多个 main 或需要输入时
        # 自动运行会产生歧义或卡住，因此只报告编译通过。
        main_class = self._java_main_class(project, sources)
        java = resolve_tool("java")
        if main_class is None or java is None:
            return self._passed("Java 编译通过（javac）。")
        if self._needs_stdin(project, sources, (".java",)):
            return self._passed("Java 编译通过；入口需要标准输入，未自动运行。")
        run = self._exec([java, "-cp", "build", main_class], project)
        if run.returncode != 0:
            return self._failed(run, f"Java 入口 {main_class} 运行未通过")
        return self._passed(f"Java 编译通过，入口 {main_class} 运行通过（退出码 0）。")

    # ------------------------------------------------------------------
    # C
    # ------------------------------------------------------------------
    def _run_c(self, project: Path) -> PytestResult:
        # 和 Java 一样，gcc 也走统一工具发现，兼容 PATH 里没有 MinGW 的情况。
        gcc = resolve_tool("gcc")
        if gcc is None:
            return self._skipped("当前环境未安装 gcc，已跳过 C 编译检查。")
        sources = sorted(str(path.relative_to(project)) for path in project.rglob("*.c"))
        if not sources:
            return self._failed_text("项目中没有 .c 源文件")
        build = project / "build"
        build.mkdir(exist_ok=True)
        # -std=c11 固定语言标准；-I. 让 #include "xxx.h" 能从项目根目录找到；
        # -lm 链接数学库，避免使用 sqrt/pow 时出现未定义引用。
        proc = self._exec(
            [gcc, "-std=c11", "-I.", "-o", "build/app", *sources, "-lm"],
            project,
        )
        if proc.returncode != 0:
            return self._failed(proc, "C 编译/链接未通过")
        if self._needs_stdin(project, sources, (".c", ".h")):
            return self._passed("C 编译与链接通过；程序需要标准输入，未自动运行。")
        # Windows 生成 app.exe，Linux/macOS 生成 app；这里两种都兼容。
        exe = build / "app.exe" if (build / "app.exe").exists() else build / "app"
        run = self._exec([str(exe.resolve())], project)
        if run.returncode != 0:
            return self._failed(run, "C 程序运行未通过")
        return self._passed("C 编译、链接与运行通过（退出码 0）。")

    # ------------------------------------------------------------------
    # HTML / CSS / JavaScript
    # ------------------------------------------------------------------
    def _run_html(self, project: Path) -> PytestResult:
        # HTML 项目不做“运行”，而是做一组静态检查：
        # 1) 页面有没有 doctype/根节点；2) 标签是否闭合；
        # 3) 引用的本地 CSS/JS 是否真的存在；4) JS 语法、CSS 花括号是否配对。
        html_files = sorted(project.rglob("*.html")) + sorted(project.rglob("*.htm"))
        if not html_files:
            return self._failed_text("项目中没有 HTML 文件")
        errors: list[str] = []
        for html_file in html_files:
            text = html_file.read_text(encoding="utf-8", errors="replace")
            # 允许 <!doctype html> 或 <html> 任一出现；两者都没有说明不是完整页面。
            if "<html" not in text.lower() and "<!doctype" not in text.lower():
                errors.append(f"{html_file.name}: 缺少 <!DOCTYPE html> 或 <html> 根节点")
            # _TagChecker 是一个简单的“标签栈”：开始标签入栈、结束标签出栈，
            # 最后还留在栈里的就是没闭合的标签。浏览器允许省略的标签不报错。
            checker = _TagChecker()
            checker.feed(text)
            checker.close()
            errors.extend(
                f"{html_file.name}: 第 {line[1]} 行 <{line[0]}> 未闭合"
                for line in checker.stack
                if line[0] not in checker.OPTIONAL_END
            )
            errors.extend(checker.errors)

            # 本地 CSS/JS 引用必须存在；外链 http(s) 不检查。
            # 例如 <link href="styles.css"> 会去项目里找 styles.css。
            for attr in re.findall(r'(?:src|href)=["\']([^"\']+)["\']', text, flags=re.I):
                if attr.startswith(("http://", "https://", "data:", "#", "mailto:")):
                    continue
                # split("?") 去掉 styles.css?v=1 这类查询参数，只检查真实文件路径。
                target = (html_file.parent / attr.split("?")[0]).resolve()
                if not target.exists():
                    errors.append(f"{html_file.name}: 引用的本地文件不存在 {attr}")

        for js_file in project.rglob("*.js"):
            # Node 也可能不在服务进程的 PATH 里，和 javac/gcc 一样走统一的工具发现。
            node = resolve_tool("node")
            if node is None:
                errors.append("未找到 Node.js，无法执行 JavaScript 语法检查")
                break
            # 用绝对路径调用 node，避免“找到了但子进程 PATH 里没有”而执行失败。
            proc = self._exec([node, "--check", str(js_file.relative_to(project))], project)
            if proc.returncode != 0:
                errors.append(f"{js_file.name}: {(proc.stderr or proc.stdout).strip()}")

        for css_file in project.rglob("*.css"):
            text = css_file.read_text(encoding="utf-8", errors="replace")
            # 最简单的 CSS 完整性检查：左花括号和右花括号数量必须相等。
            if text.count("{") != text.count("}"):
                errors.append(f"{css_file.name}: CSS 花括号不匹配")

        if errors:
            return self._failed_text("\n".join(errors))
        return self._passed(f"HTML/CSS/JS 静态检查通过（{len(html_files)} 个页面）。")

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _java_main_class(project: Path, sources: list[str]) -> str | None:
        """找出唯一的 ``public static void main`` 入口类，多个入口时返回 None。"""
        candidates: list[str] = []
        for source in sources:
            text = (project / source).read_text(encoding="utf-8", errors="replace")
            if not re.search(r"public\s+static\s+void\s+main\s*\(", text):
                continue
            package = re.search(r"package\s+([\w.]+)\s*;", text)
            stem = Path(source).stem
            candidates.append(f"{package.group(1)}.{stem}" if package else stem)
        return candidates[0] if len(candidates) == 1 else None

    @staticmethod
    def _needs_stdin(project: Path, sources: list[str], suffixes: tuple[str, ...]) -> bool:
        """源码里出现标准输入调用时不做自动运行，避免交互式程序阻塞。"""
        markers = (
            "scanf",
            "fgets",
            "getchar",
            "gets(",
            "getline",
            "stdin",
            "scanner",
            "system.in",
            "bufferedreader",
            "console.readline",
        )
        for source in sources:
            if not source.lower().endswith(suffixes):
                continue
            text = (project / source).read_text(encoding="utf-8", errors="replace").lower()
            if any(marker in text for marker in markers):
                return True
        return False

    def _exec(self, command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
            )
        except FileNotFoundError:
            return subprocess.CompletedProcess(command, 127, "", f"命令不存在：{command[0]}")
        except subprocess.TimeoutExpired as exc:
            return subprocess.CompletedProcess(command, -1, "", f"执行超时：{exc}")

    @staticmethod
    def _passed(message: str) -> PytestResult:
        return PytestResult(
            returncode=0,
            total=1,
            passed=1,
            failed=0,
            traceback=message,
            all_green=True,
        )

    @staticmethod
    def _failed(proc: subprocess.CompletedProcess[str], title: str) -> PytestResult:
        detail = (proc.stderr or proc.stdout or "").strip()
        return PytestResult(
            returncode=proc.returncode,
            total=1,
            passed=0,
            failed=1,
            traceback=f"{title}：\n{detail[-2000:]}",
            all_green=False,
        )

    @staticmethod
    def _failed_text(message: str) -> PytestResult:
        return PytestResult(
            returncode=1,
            total=1,
            passed=0,
            failed=1,
            traceback=message[-2000:],
            all_green=False,
        )

    @staticmethod
    def _skipped(message: str) -> PytestResult:
        # 工具缺失不能伪装成通过；记为失败但保留明确原因，避免误判项目可用。
        return PytestResult(
            returncode=1,
            total=1,
            passed=0,
            failed=1,
            traceback=message,
            all_green=False,
        )
