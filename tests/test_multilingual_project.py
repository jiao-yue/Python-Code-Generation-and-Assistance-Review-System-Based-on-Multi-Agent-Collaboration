"""多语言、多文件项目生成链路的回归测试。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from config import settings
from models.chat_schemas import ConfirmedRequirement, ProjectFile
from services.chat.chat_llm import ChatLLMService
from services.chat.language_detect import (
    detect_file_hints,
    detect_language,
    detect_project_type,
    normalize_language,
)
from services.export.export_service import build_conversation_export
from services.runtime.chat_workspace import ChatWorkspace
from services.runtime.project_runner import ProjectRunner, resolve_tool


@pytest.fixture()
def offline(monkeypatch: pytest.MonkeyPatch):
    """强制离线，保证多语言项目测试不依赖真实 API。"""
    monkeypatch.setattr(settings, "FORCE_MOCK", True)
    return settings


def test_language_detection() -> None:
    """中英文关键词都能识别四种目标语言与项目形态。"""
    assert detect_language("用 Java 写一个学生管理系统") == "java"
    assert detect_language("用 C 语言实现链表") == "c"
    assert detect_language("做一个 HTML 购物页面") == "html"
    assert detect_language("写一个 Python 函数") == "python"
    assert normalize_language("前端", "") == "html"
    assert detect_file_hints("请生成 index.html 与 src/Main.java") == [
        "index.html",
        "src/Main.java",
    ]
    assert detect_project_type("用 HTML 做购物网页", "html", []) == "project"
    assert detect_project_type("写一个求平均值的函数", "python", []) == "function"


@pytest.mark.parametrize(
    ("requirement", "language"),
    [
        ("用HTML做一个购物网页", "html"),
        ("用Java做一个控制台计算器项目", "java"),
        ("用C语言做一个命令行计算器项目", "c"),
        ("用Python做一个待办事项管理项目", "python"),
    ],
)
def test_offline_multilanguage_project_pipeline(offline, requirement: str, language: str) -> None:
    """离线模式也能产出多文件项目，并通过对应语言的检查。"""
    from graph.chat_graph import run_chat_pipeline

    if language == "java" and resolve_tool("javac") is None:
        pytest.skip("本机未安装 javac")
    if language == "c" and resolve_tool("gcc") is None:
        pytest.skip("本机未安装 gcc")

    state = run_chat_pipeline(mode="generate", raw_requirement=requirement)
    assert state["status"] == "COMPLETED"
    assert state["language"] == language
    assert state["project_type"] == "project"
    files = state["project_files"]
    assert len(files) >= 2
    assert any(item.path.lower().startswith("readme") for item in files)
    assert any(item.path == state["entry_file"] for item in files)
    assert state["pytest_result"].all_green
    assert state["versions"][0].files
    assert state["versions"][0].language == language


def test_project_runner_html_checks_links(tmp_path: Path) -> None:
    """HTML 检查应发现缺失的本地 CSS/JS 引用。"""
    good = tmp_path / "good"
    good.mkdir()
    (good / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="styles.css"></head>'
        '<body><script src="app.js"></script></body></html>',
        encoding="utf-8",
    )
    (good / "styles.css").write_text("body { margin: 0; }", encoding="utf-8")
    (good / "app.js").write_text("console.log('ok');", encoding="utf-8")
    result = ProjectRunner().run(good, "html")
    assert result.all_green, result.traceback

    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "index.html").write_text(
        '<!DOCTYPE html><html><head><link rel="stylesheet" href="missing.css"></head></html>',
        encoding="utf-8",
    )
    result = ProjectRunner().run(bad, "html")
    assert not result.all_green
    assert "missing.css" in result.traceback


def test_workspace_rejects_path_traversal(tmp_path: Path) -> None:
    """项目文件路径不能逃逸运行目录。"""
    ws = ChatWorkspace("unit_traversal")
    with pytest.raises(ValueError):
        ws.write_project([ProjectFile(path="../evil.py", content="x = 1")])
    with pytest.raises(ValueError):
        ws.write_project([ProjectFile(path="C:/Windows/evil.py", content="x = 1")])
    ws.cleanup()


def test_project_runner_runs_noninteractive_java_and_c(tmp_path: Path) -> None:
    """无标准输入的 Java/C 项目应完成编译并实际运行一次。"""
    if resolve_tool("javac") is None or resolve_tool("java") is None:
        pytest.skip("本机未安装 JDK")
    java_dir = tmp_path / "java"
    java_dir.mkdir()
    (java_dir / "Hello.java").write_text(
        'public class Hello { public static void main(String[] args) { '
        'System.out.println("hello"); } }',
        encoding="utf-8",
    )
    result = ProjectRunner().run(java_dir, "java")
    assert result.all_green, result.traceback
    assert "运行通过" in result.traceback

    if resolve_tool("gcc") is None:
        pytest.skip("本机未安装 gcc")
    c_dir = tmp_path / "c"
    c_dir.mkdir()
    (c_dir / "hello.c").write_text(
        '#include <stdio.h>\nint main(void) { printf("hello\\n"); return 0; }',
        encoding="utf-8",
    )
    result = ProjectRunner().run(c_dir, "c")
    assert result.all_green, result.traceback
    assert "运行通过" in result.traceback


def test_normalize_project_keeps_readme_markdown(offline) -> None:
    """README 里的代码围栏不能被当成“外层代码围栏”整段裁掉。"""
    service = ChatLLMService()
    readme = (
        "# Demo\n\n"
        "## 运行方式\n\n"
        "```bash\nopen index.html\n```\n\n"
        "这是项目说明，不能被截断。\n"
    )
    confirmed = ConfirmedRequirement(function_name="main", restated_requirement="做个网页")
    result = service._normalize_project(
        {
            "project_name": "demo",
            "language": "html",
            "entry_file": "index.html",
            "run_command": "open index.html",
            "files": [
                {"path": "index.html", "content": "<!DOCTYPE html><html></html>"},
                {
                    "path": "app.js",
                    "content": "下面是代码：\n```javascript\nconsole.log('ok');\n```",
                },
                {"path": "README.md", "content": readme},
            ],
        },
        confirmed,
    )
    readme_file = next(item for item in result["files"] if item.path == "README.md")
    assert "# Demo" in readme_file.content
    assert "这是项目说明，不能被截断。" in readme_file.content
    assert "open index.html" in readme_file.content
    js_file = next(item for item in result["files"] if item.path == "app.js")
    # 非 Markdown 文件的“下面是代码：”说明应被去掉，只保留真正代码。
    assert js_file.content == "console.log('ok');"


def test_normalize_project_allows_empty_package_init(offline) -> None:
    """Python 包中的 __init__.py 可以是空文件，不能被当成生成失败。"""
    service = ChatLLMService()
    confirmed = ConfirmedRequirement(function_name="main", restated_requirement="做个 Python 项目")
    result = service._normalize_project(
        {
            "project_name": "demo_py",
            "language": "python",
            "entry_file": "main.py",
            "run_command": "python main.py",
            "files": [
                {"path": "main.py", "content": "print('ok')\n"},
                {"path": "pkg/__init__.py", "content": ""},
                {"path": "README.md", "content": "# Demo\n\n运行：python main.py\n"},
            ],
        },
        confirmed,
    )
    init_file = next(item for item in result["files"] if item.path == "pkg/__init__.py")
    assert init_file.content == ""


def test_export_contains_project_files() -> None:
    """ZIP 导出应保留多文件目录结构。"""
    data = {
        "run_id": "r1",
        "requirement": {"title": "购物网页"},
        "versions": [
            {
                "version_no": 1,
                "round": 0,
                "language": "html",
                "files": [
                    {"path": "index.html", "content": "<html></html>"},
                    {"path": "styles.css", "content": "body{}"},
                ],
                "review": None,
                "pytest": {},
            }
        ],
        "final_files": [
            {"path": "index.html", "content": "<html></html>"},
            {"path": "styles.css", "content": "body{}"},
            # 非法路径应被重命名为 unnamed.txt，且只能出现一层 files/ 前缀。
            {"path": "../evil.py", "content": "print('x')"},
        ],
        "final_review": None,
        "final_pytest": {},
    }
    conversation = {
        "id": "c_test",
        "title": "测试",
        "mode": "generate",
        "messages": [
            {"role": "user", "kind": "text", "text": "做个网页"},
            {"role": "assistant", "kind": "result", "data": data},
        ],
    }
    payload = build_conversation_export(conversation, scope="latest")
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        names = set(zf.namelist())
    assert "final/files/index.html" in names
    assert "final/files/styles.css" in names
    assert "versions/round_00_v01/files/index.html" in names
    assert "final/files/unnamed.txt" in names
    assert "final/files/files/unnamed.txt" not in names
