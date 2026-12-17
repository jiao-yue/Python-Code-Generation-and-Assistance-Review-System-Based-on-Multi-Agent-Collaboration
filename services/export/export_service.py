"""会话结果导出服务。

把 MySQL 中保存的最终结果整理成 ZIP，供论文归档、答辩演示和复现实验使用。
导出只读取已有结果，不重新调用大模型，因此不会产生额外费用或改变会话状态。
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from typing import Any

from config import settings


class ExportError(Exception):
    """导出失败（无结果、结果损坏或包体过大）。"""


class ExportTooLarge(ExportError):
    """导出包超过配置上限。"""


def _safe_json(value: Any) -> str:
    """统一使用 UTF-8 友好的 JSON 文本，保留中文。"""
    return json.dumps(value, ensure_ascii=False, indent=2)


def _requirement_text(data: dict[str, Any]) -> str:
    """把需求契约或原始输入整理成 requirement.md。"""
    requirement = data.get("requirement") or {}
    raw_input = str(data.get("raw_input") or "").strip()
    parts: list[str] = []
    if raw_input:
        parts.append(f"# 原始需求\n\n{raw_input}\n")
    if isinstance(requirement, dict) and requirement:
        title = str(requirement.get("title") or "").strip()
        if title:
            parts.append(f"# 确认后的需求：{title}\n")
        mapping = [
            ("restated_requirement", "需求重述"),
            ("inputs", "输入"),
            ("outputs", "输出"),
            ("edge_cases", "边界与异常"),
            ("constraints", "实现约束"),
            ("acceptance_criteria", "验收标准"),
            ("assumptions", "假设"),
        ]
        for key, label in mapping:
            value = requirement.get(key)
            if not value:
                continue
            if isinstance(value, list):
                body = "\n".join(f"- {item}" for item in value)
            else:
                body = str(value)
            parts.append(f"## {label}\n\n{body}\n")
    return "\n".join(parts).strip() + "\n" if parts else "# 需求\n\n（无记录）\n"


def _review_markdown(report: dict[str, Any] | None) -> str:
    """把审核报告渲染成 Markdown。"""
    if not report:
        return "# 审核报告\n\n（无记录）\n"
    lines = ["# 审核报告\n"]
    passed = report.get("passed")
    lines.append(f"- 结论：{'通过' if passed else '未通过'}")
    summary = str(report.get("summary") or "").strip()
    if summary:
        lines.append(f"- 摘要：{summary}")
    scorecard = report.get("scorecard") or {}
    if scorecard:
        lines.append(f"- 总分：{scorecard.get('overall_score', '-')}")
        lines.append(f"- 等级：{scorecard.get('grade', '-')}")
        lines.append(f"- 质量门禁：{'通过' if scorecard.get('gate_passed') else '未通过'}")
        top_actions = scorecard.get("top_actions") or []
        if top_actions:
            lines.append("\n## 优先改进项\n")
            lines.extend(f"- {item}" for item in top_actions)
    items = report.get("items") or []
    lines.append("\n## 问题清单\n")
    if not items:
        lines.append("未发现阻断/主要问题。\n")
    else:
        lines.append("| 等级 | 视角 | 文件 | 行号 | 类型 | 描述 | 修改建议 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for item in items:
            line_no = item.get("line_no")
            lines.append(
                "| {severity} | {view} | {file} | {line} | {kind} | {desc} | {suggestion} |".format(
                    severity=item.get("severity", ""),
                    view=item.get("view", ""),
                    file=str(item.get("file_path", "") or "-").replace("|", "\\|"),
                    line=line_no if line_no is not None else "-",
                    kind=str(item.get("issue_type", "")).replace("|", "\\|"),
                    desc=str(item.get("description", "")).replace("|", "\\|"),
                    suggestion=str(item.get("suggestion", "") or "-").replace("|", "\\|"),
                )
            )
    return "\n".join(lines).strip() + "\n"


def _safe_path(path: str) -> str:
    """导出时再次校验项目内相对路径，防止 ZIP 内出现绝对路径或 ../。

    返回值只包含“项目内相对路径”，不包含 files/ 前缀；前缀由
    _write_project_files() 统一拼接。否则非法路径会变成 files/files/unnamed.txt。
    """
    clean = str(path or "").replace("\\", "/").strip()
    if clean.startswith("./"):
        clean = clean[2:]
    # 去掉空段和 "."，例如 src//./main.py 会变成 src/main.py。
    parts = [part for part in clean.split("/") if part not in {"", "."}]
    # parts[0].endswith(":") 拦 C:/、D:/ 这类 Windows 盘符绝对路径。
    if not parts or ".." in parts or parts[0].endswith(":"):
        return "unnamed.txt"
    return "/".join(parts)


def _write_project_files(
    zf: zipfile.ZipFile, prefix: str, files: list[dict[str, Any]]
) -> None:
    """按项目相对路径写入多文件产物。"""
    for item in files:
        if not isinstance(item, dict):
            continue
        # 这里的 prefix 已经包含 "final/" 或 "versions/..."，
        # 再拼一层 files/ 表示“项目源码目录”，所以 _safe_path 不能再返回 files/ 前缀。
        path = _safe_path(str(item.get("path") or ""))
        zf.writestr(f"{prefix}files/{path}", str(item.get("content") or ""))


def _write_result(zf: zipfile.ZipFile, prefix: str, data: dict[str, Any], user_text: str) -> None:
    """把一个结果写成固定的导出目录结构（兼容单文件与多文件项目）。"""
    zf.writestr(f"{prefix}requirement.md", _requirement_text(data))
    zf.writestr(f"{prefix}result.json", _safe_json(data))

    versions = data.get("versions") or []
    for version in versions:
        round_no = int(version.get("round", 0) or 0)
        version_no = int(version.get("version_no", round_no + 1) or 1)
        base = f"{prefix}versions/round_{round_no:02d}_v{version_no:02d}/"
        if version.get("files"):
            _write_project_files(zf, base, version["files"])
            zf.writestr(
                f"{base}project.json",
                _safe_json(
                    {
                        "language": version.get("language", ""),
                        "project_name": version.get("project_name", ""),
                        "entry_file": version.get("entry_file", ""),
                        "run_command": version.get("run_command", ""),
                    }
                ),
            )
        else:
            zf.writestr(f"{base}solution.py", str(version.get("solution_code") or ""))
            zf.writestr(f"{base}test_solution.py", str(version.get("test_code") or ""))
        zf.writestr(f"{base}review.md", _review_markdown(version.get("review")))
        zf.writestr(f"{base}pytest.json", _safe_json(version.get("pytest") or {}))

    final_files = data.get("final_files") or []
    if final_files:
        _write_project_files(zf, f"{prefix}final/", final_files)
        zf.writestr(
            f"{prefix}final/project.json",
            _safe_json(
                {
                    "language": data.get("language", ""),
                    "project_name": data.get("project_name", ""),
                    "entry_file": data.get("entry_file", ""),
                    "run_command": data.get("run_command", ""),
                }
            ),
        )
    else:
        zf.writestr(f"{prefix}final/solution.py", str(data.get("final_code") or ""))
    zf.writestr(f"{prefix}final/review.md", _review_markdown(data.get("final_review")))
    zf.writestr(f"{prefix}final/pytest.json", _safe_json(data.get("final_pytest") or {}))
    zf.writestr(f"{prefix}final/result.json", _safe_json(data))
    # 普通聊天结果：额外导出文字回复，方便离线阅读
    if data.get("chat_reply"):
        zf.writestr(f"{prefix}final/reply.md", str(data.get("chat_reply") or ""))

    # 仅审核模式保留原始被审代码，方便和审核报告对照。
    if data.get("mode") == "review" and user_text:
        zf.writestr(f"{prefix}reviewed_code.py", user_text)


def build_conversation_export(conversation: dict[str, Any], scope: str = "latest") -> bytes:
    """构建会话 ZIP。

    :param conversation: chat_memory.get_conversation() 的返回值
    :param scope: latest 只导出最后一次结果；all 导出所有轮次结果
    :raises ExportError: 没有结果或结果无法解析
    """
    messages = conversation.get("messages") or []
    results: list[tuple[int, dict[str, Any], str]] = []
    last_user_text = ""
    for index, message in enumerate(messages):
        if message.get("role") == "user" and message.get("kind") == "text":
            last_user_text = str(message.get("text") or "")
            continue
        if message.get("role") != "assistant" or message.get("kind") != "result":
            continue
        data = message.get("data")
        if not isinstance(data, dict):
            continue
        results.append((index, data, last_user_text))

    if not results:
        raise ExportError("该会话还没有可导出的结果")

    selected = results[-1:] if scope == "latest" else results

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        manifest_files: list[str] = []
        for offset, (_index, data, user_text) in enumerate(selected, start=1):
            prefix = (
                f"turns/{offset:02d}_{data.get('run_id', 'run')}/" if scope == "all" else ""
            )
            _write_result(zf, prefix, data, user_text)
            manifest_files.append(prefix)

        manifest = {
            "conversation_id": conversation.get("id", ""),
            "title": conversation.get("title", ""),
            "mode": conversation.get("mode", ""),
            "scope": scope,
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "result_count": len(selected),
            "directories": manifest_files,
        }
        zf.writestr("manifest.json", _safe_json(manifest))

    payload = buffer.getvalue()
    if len(payload) > settings.EXPORT_MAX_BYTES:
        raise ExportTooLarge(
            f"导出包过大（{len(payload)} 字节，上限 {settings.EXPORT_MAX_BYTES} 字节）"
        )
    return payload
