"""调试辅助能力测试：启动参数、环境自检格式与模型名匹配。"""

from __future__ import annotations

from main import build_parser
from scripts.doctor import FAIL, PASS, WARN, CheckResult, _model_present, report_checks


def test_build_parser_supports_debug_flags() -> None:
    """命令行应支持 --reload / --debug / --doctor 且默认关闭。"""
    parser = build_parser()
    defaults = parser.parse_args([])
    assert defaults.host == "0.0.0.0"
    assert defaults.port == 8000
    assert defaults.reload is False
    assert defaults.debug is False
    assert defaults.doctor is False

    args = parser.parse_args(["--host", "127.0.0.1", "--port", "8010", "--reload", "--debug"])
    assert args.host == "127.0.0.1"
    assert args.port == 8010
    assert args.reload is True
    assert args.debug is True


def test_model_present_matches_latest_suffix() -> None:
    """Ollama 模型名应兼容省略 :latest 的写法。"""
    assert _model_present("qwen3.5:4b", ["qwen3.5:4b", "llama3:latest"]) is True
    assert _model_present("qwen3.5:4b", ["qwen3.5:latest"]) is False
    assert _model_present("llama3", ["llama3:latest"]) is True
    assert _model_present("", ["llama3:latest"]) is False


def test_report_checks_prints_hints_and_exit_code(capsys) -> None:
    """自检报告应打印每项结果、修复提示与汇总，失败时返回 1。"""
    checks = [
        CheckResult(PASS, "Python 版本", "3.13 正常"),
        CheckResult(WARN, "MySQL", "未连接", "检查口令"),
    ]
    assert report_checks(checks) == 0
    output = capsys.readouterr().out
    assert "[通过] Python 版本：3.13 正常" in output
    assert "[提醒] MySQL：未连接" in output
    assert "提示：检查口令" in output
    assert "1 项通过 / 1 项提醒 / 0 项失败" in output

    failed = [CheckResult(FAIL, "前端文件", "缺少 app.js", "恢复 web/")]
    assert report_checks(failed) == 1
    assert "[失败] 前端文件：缺少 app.js" in capsys.readouterr().out