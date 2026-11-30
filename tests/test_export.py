"""结果导出服务与接口测试。"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from services.export_service import ExportError, build_conversation_export


def _conversation() -> dict:
    """构造一条包含两次结果的会话，覆盖 latest/all 两种导出范围。"""
    result = {
        "mode": "generate",
        "run_id": "run-1",
        "status": "COMPLETED",
        "requirement": {
            "title": "平均值",
            "function_name": "average",
            "restated_requirement": "计算数字列表平均值，空列表返回 0.0",
            "inputs": ["numbers: list[float]"],
            "outputs": "float",
            "edge_cases": ["空列表返回 0.0"],
            "constraints": ["禁用 eval/exec"],
            "acceptance_criteria": ["average([]) == 0.0"],
        },
        "versions": [
            {
                "version_no": 1,
                "round": 0,
                "solution_code": "def average(numbers):\n    return sum(numbers) / len(numbers)\n",
                "test_code": (
                    "from solution import average\n\n"
                    "def test_empty():\n    assert average([]) == 0.0\n"
                ),
                "review": {
                    "passed": False,
                    "summary": "空列表会除零",
                    "items": [
                        {
                            "severity": "阻断",
                            "view": "logic",
                            "line_no": 2,
                            "issue_type": "除零",
                            "description": "空列表触发 ZeroDivisionError",
                            "suggestion": "先判断空列表",
                        }
                    ],
                    "scorecard": {"overall_score": 55, "grade": "D", "gate_passed": False},
                },
                "pytest": {"returncode": 1, "total": 1, "passed": 0, "failed": 1},
            }
        ],
        "final_code": "def average(numbers):\n    return sum(numbers) / len(numbers)\n",
        "final_review": {"passed": False, "items": [], "summary": "未通过"},
        "final_pytest": {"returncode": 1, "total": 1, "passed": 0, "failed": 1},
        "repair_rounds": 0,
        "raw_input": "写一个平均值函数",
    }
    return {
        "id": "conv-123",
        "title": "平均值测试",
        "mode": "generate",
        "messages": [
            {"role": "user", "kind": "text", "text": "写一个平均值函数"},
            {"role": "assistant", "kind": "result", "data": result},
            {"role": "user", "kind": "text", "text": "再修一下"},
            {"role": "assistant", "kind": "result", "data": {**result, "run_id": "run-2"}},
        ],
    }


def test_export_latest_contains_expected_files() -> None:
    payload = build_conversation_export(_conversation(), scope="latest")
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "requirement.md" in names
        assert "final/solution.py" in names
        assert "final/review.md" in names
        assert "versions/round_00_v01/solution.py" in names
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["result_count"] == 1
        assert manifest["scope"] == "latest"
        assert manifest["conversation_id"] == "conv-123"


def test_export_all_contains_both_results() -> None:
    payload = build_conversation_export(_conversation(), scope="all")
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        names = zf.namelist()
        assert any(name.startswith("turns/01_run-1/") for name in names)
        assert any(name.startswith("turns/02_run-2/") for name in names)
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["result_count"] == 2


def test_export_without_result_raises() -> None:
    with pytest.raises(ExportError):
        build_conversation_export({"id": "x", "messages": []}, scope="latest")


def test_export_endpoint_returns_zip(monkeypatch) -> None:
    from api import server

    monkeypatch.setattr(server.chat_memory, "get_conversation", lambda _id: _conversation())
    client = TestClient(server.app)
    response = client.get("/api/conversations/conv-123/export?format=zip&scope=latest")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "attachment" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        assert "manifest.json" in zf.namelist()


def test_export_endpoint_rejects_bad_scope(monkeypatch) -> None:
    from api import server

    monkeypatch.setattr(server.chat_memory, "get_conversation", lambda _id: _conversation())
    client = TestClient(server.app)
    response = client.get("/api/conversations/conv-123/export?scope=bad")
    assert response.status_code == 400
