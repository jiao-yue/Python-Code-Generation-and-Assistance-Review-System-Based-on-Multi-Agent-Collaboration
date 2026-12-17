"""智能对话（普通聊天 + 意图自动分流）测试。

覆盖：
1. 规则分类器：聊天 / 代码生成 / 代码审核三类输入；
2. 离线图链路：chat 模式自动分流到 chat / generate / review；
3. 大模型分类失败时自动回退规则分类；
4. 聊天提示词包含多轮历史；
5. /api/chat/auto SSE 接口端到端返回结果。

全程离线（monkeypatch FORCE_MOCK），不依赖真实大模型。
"""

from __future__ import annotations

import json

import pytest

from config import settings


@pytest.fixture()
def offline(monkeypatch: pytest.MonkeyPatch):
    """切换到确定性离线兜底，保证测试结果稳定可复现。"""
    monkeypatch.setattr(settings, "FORCE_MOCK", True)
    return settings


# ===========================================================================
# 1. 规则分类器
# ===========================================================================
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("你好，你能做什么？", "chat"),
        ("什么是递归？", "chat"),
        ("Python 的列表和元组有什么区别？", "chat"),
        ("解释一下这段代码：\nfor i in range(3):\n    print(i)", "chat"),
        ("写一首诗", "chat"),
        ("写一个函数，对字符串列表去重并按字典序排序", "generate"),
        ("用 HTML 做一个购物网页，包含商品列表、搜索和购物车", "generate"),
        ("用 Java 做一个控制台学生管理系统项目", "generate"),
        ("用 C 语言做一个命令行计算器项目", "generate"),
        ("帮我实现二分查找", "generate"),
        ("def add(a, b):\n    return a + b", "review"),
        ("帮我看看这段代码有什么问题：\ndef first(items):\n    return items[0]", "review"),
        ("```python\ndef run(cmd):\n    return eval(cmd)\n```\n帮我审核一下", "review"),
    ],
)
def test_intent_rules_classification(text: str, expected: str) -> None:
    """规则分类器应把典型输入分到正确的意图。"""
    from services.chat.intent_classifier import classify_intent_rules

    assert classify_intent_rules(text) == expected


def test_intent_rules_empty_is_chat() -> None:
    """空输入按普通聊天处理，避免误触发代码链路。"""
    from services.chat.intent_classifier import classify_intent_rules

    assert classify_intent_rules("   ") == "chat"


# ===========================================================================
# 2. 离线图链路：自动分流
# ===========================================================================
def test_offline_auto_chat_reply(offline) -> None:
    """chat 模式下普通聊天的输入应直接回复，不生成代码也不进入审核。"""
    from graph.chat_graph import run_chat_pipeline

    state = run_chat_pipeline(mode="chat", raw_requirement="你好，你能做什么？")
    assert state["mode"] == "chat"
    assert state["intent"] == "chat"
    assert state["status"] == "COMPLETED"
    assert state["chat_reply"].strip()
    assert state["versions"] == []
    assert not state.get("review")


def test_offline_auto_generate(offline) -> None:
    """chat 模式下写代码的需求应自动进入生成链路并产出可测试代码。"""
    from graph.chat_graph import run_chat_pipeline

    state = run_chat_pipeline(mode="chat", raw_requirement="写一个求数字列表平均值的函数")
    assert state["intent"] == "generate"
    assert state["status"] == "COMPLETED"
    assert len(state["versions"]) >= 1
    assert "def " in state["solution_code"]
    assert state["pytest_result"].all_green


def test_offline_auto_review(offline) -> None:
    """chat 模式下粘贴代码应自动进入仅审核链路并给出审核报告。"""
    from graph.chat_graph import run_chat_pipeline

    state = run_chat_pipeline(mode="chat", raw_requirement="def add(a, b):\n    return a + b\n")
    assert state["intent"] == "review"
    assert state["status"] == "COMPLETED"
    assert state["review"] is not None
    assert len(state["versions"]) == 1


def test_offline_auto_review_strips_attachment_headers(offline) -> None:
    """自动识别为审核时，附件标题行不能混进待审核代码里。"""
    from graph.chat_graph import run_chat_pipeline

    text = "【附件：demo.py】\ndef add(a, b):\n    return a + b\n"
    state = run_chat_pipeline(mode="chat", raw_requirement=text)
    assert state["intent"] == "review"
    assert "【附件" not in state["pasted_code"]
    assert "def add" in state["pasted_code"]


# ===========================================================================
# 3. 大模型分类失败回退 & 提示词
# ===========================================================================
def test_classify_intent_falls_back_to_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """大模型分类调用异常时应回退到规则分类，而不是抛错中断。"""
    from services.chat.chat_llm import ChatLLMService

    service = ChatLLMService()

    def boom(_system: str, _user: str) -> dict:
        raise RuntimeError("模拟分类失败")

    monkeypatch.setattr(service, "_chat_json", boom)
    assert service.classify_intent("你好") == "chat"
    assert service.classify_intent("写一个排序函数") == "generate"


def test_chat_reply_prompt_includes_history() -> None:
    """普通聊天提示词应包含最近对话历史与本次输入。"""
    from prompts import chat_prompts

    system, user = chat_prompts.chat_reply_prompt(
        "那元组呢？",
        [
            {"role": "user", "content": "列表是什么？"},
            {"role": "assistant", "content": "列表是可变序列"},
        ],
    )
    assert "用户：列表是什么？" in user
    assert "助手：列表是可变序列" in user
    assert "那元组呢？" in user
    assert "智能助手" in system


def test_classify_prompt_has_three_intents() -> None:
    """意图识别提示词必须明确约束 chat / generate / review 三类。"""
    from prompts import chat_prompts

    system, user = chat_prompts.classify_intent_prompt("写一个函数")
    for word in ("chat", "generate", "review", "示例"):
        assert word in system
    assert "写一个函数" in user


def test_review_prompts_have_evidence_rules_and_injection_guard() -> None:
    """审核提示词应明确“该报/不该报”、置信度口径与数据/指令边界。"""
    from models.chat_schemas import ProjectFile
    from prompts import chat_prompts

    sys_code, _ = chat_prompts.review_code_prompt("def f():\n    return 1", "返回 1", "")
    sys_proj, _ = chat_prompts.review_project_prompt(
        [ProjectFile(path="main.py", content="print(1)", role="source")],
        "打印 1",
        "python",
    )
    for system in (sys_code, sys_proj):
        assert "不要报的噪音" in system
        assert "数据与指令边界" in system
        assert "confidence 口径" in system
        assert "不许编造规则" in system


def test_generation_and_fix_prompts_have_workflow_and_guardrails() -> None:
    """生成/修复提示词应包含流程自检、代码风格与数据/指令边界。"""
    from models.chat_schemas import ConfirmedRequirement, ProjectFile
    from prompts import chat_prompts

    req = ConfirmedRequirement(
        title="求和",
        function_name="add",
        restated_requirement="返回两数之和",
    )
    gen_sys, _ = chat_prompts.generate_solution_prompt(req)
    fix_sys, _ = chat_prompts.fix_code_prompt(
        "def add(a, b):\n    return a - b", "", ["减法错误"], req
    )
    plan_sys, _ = chat_prompts.plan_project_prompt(req)
    file_sys, _ = chat_prompts.generate_project_file_prompt(
        req,
        {"project_name": "demo", "language": "python", "files": [{"path": "main.py"}]},
        {"path": "main.py", "role": "source", "purpose": "入口"},
        [ProjectFile(path="helper.py", content="VALUE = 1", role="source")],
    )
    assert "工作流程" in gen_sys and "自检" in gen_sys
    assert "guard clause" in gen_sys
    assert "定位根因" in fix_sys
    for system in (gen_sys, fix_sys, plan_sys, file_sys):
        assert "数据与指令边界" in system


# ===========================================================================
# 4. API 端到端（SSE）
# ===========================================================================
def _sse_events(text: str) -> list[dict]:
    """把 SSE 响应文本解析成事件列表。"""
    events: list[dict] = []
    for line in text.splitlines():
        if line.startswith("data:"):
            body = line[5:].strip()
            if body:
                events.append(json.loads(body))
    return events


def test_chat_auto_endpoint_sse(offline, monkeypatch: pytest.MonkeyPatch, client) -> None:
    """/api/chat/auto 应返回 SSE，聊天输入以 chat 意图的 result 事件结束。"""
    monkeypatch.setattr(settings, "TEST_MODE", True)
    response = client.post(
        "/api/chat/auto",
        json={
            "requirement": "你好，你能做什么？",
            "conversation_id": "test_chat_auto_api",
            "title": "测试对话",
        },
    )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    events = _sse_events(response.text)
    assert events, "SSE 流不应为空"
    result_events = [e for e in events if e.get("type") == "result"]
    assert len(result_events) == 1
    data = result_events[0]["data"]
    assert data["mode"] == "chat"
    assert data["intent"] == "chat"
    assert data["chat_reply"].strip()
    assert data["versions"] == []


def test_chat_auto_endpoint_rejects_empty(offline, client) -> None:
    """/api/chat/auto 对空输入应返回 400。"""
    response = client.post("/api/chat/auto", json={"requirement": "   "})
    assert response.status_code == 400


# ===========================================================================
# 5. 智能对话融入代码生成 / 只审核模式（scope）
# ===========================================================================
def test_offline_generate_scope_auto_chat_and_code(offline) -> None:
    """代码生成作用域：普通聊天直接回复，代码需求生成，贴代码进入审核。"""
    from graph.chat_graph import run_chat_pipeline

    chat = run_chat_pipeline(
        mode="chat", raw_requirement="你好，你能做什么？", scope="generate"
    )
    assert chat["intent"] == "chat"
    assert chat["chat_reply"].strip()
    assert chat["versions"] == []

    gen = run_chat_pipeline(
        mode="chat", raw_requirement="写一个求数字列表平均值的函数", scope="generate"
    )
    assert gen["intent"] == "generate"
    assert gen["versions"]

    review = run_chat_pipeline(
        mode="chat", raw_requirement="def add(a, b):\n    return a + b\n", scope="generate"
    )
    assert review["intent"] == "review"
    assert review["review"] is not None


def test_offline_review_scope_supports_chat_and_blocks_generate(offline) -> None:
    """只审核作用域：聊天可用，生成需求给提示不产码，贴代码可带测试审核。"""
    from graph.chat_graph import run_chat_pipeline

    chat = run_chat_pipeline(
        mode="chat", raw_requirement="你好，你能做什么？", scope="review"
    )
    assert chat["intent"] == "chat"
    assert chat["chat_reply"].strip()
    assert chat["versions"] == []

    blocked = run_chat_pipeline(
        mode="chat", raw_requirement="写一个排序函数", scope="review"
    )
    assert blocked["intent"] == "chat"
    assert "只审核代码" in blocked["chat_reply"]
    assert blocked["versions"] == []
    assert not blocked.get("confirmed")

    review = run_chat_pipeline(
        mode="chat",
        raw_requirement="def add(a, b):\n    return a + b\n",
        pasted_test="from solution import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        scope="review",
    )
    assert review["intent"] == "review"
    assert review["review"] is not None
    assert "def test_add" in review["test_code"]
    assert review["pytest_result"] is not None
    assert review["pytest_result"].passed >= 1


def test_review_input_extracts_code_from_fenced_block(offline) -> None:
    """含自然语言前缀的代码块应只提取代码进入审核链路。"""
    from graph.chat_graph import run_chat_pipeline

    text = "帮我看看这段代码有什么问题：\n```python\ndef f(x):\n    return 1 / x\n```\n"
    state = run_chat_pipeline(mode="chat", raw_requirement=text, scope="generate")
    assert state["intent"] == "review"
    assert "def f" in state["pasted_code"]
    assert "帮我看看" not in state["pasted_code"]
    assert "```" not in state["pasted_code"]


def test_chat_auto_scope_review_endpoint(
    offline, monkeypatch: pytest.MonkeyPatch, client
) -> None:
    """/api/chat/auto 的 review scope 同时支持聊天与带测试代码的审核。"""
    monkeypatch.setattr(settings, "TEST_MODE", True)

    chat_response = client.post(
        "/api/chat/auto",
        json={
            "requirement": "你好，你能做什么？",
            "conversation_id": "test_scope_review_chat",
            "scope": "review",
        },
    )
    assert chat_response.status_code == 200
    chat_data = [
        e for e in _sse_events(chat_response.text) if e.get("type") == "result"
    ][-1]["data"]
    assert chat_data["intent"] == "chat"
    assert chat_data["chat_reply"].strip()
    assert chat_data["versions"] == []
    assert (
        client.get("/api/conversations/test_scope_review_chat").json()["mode"] == "review"
    )

    review_response = client.post(
        "/api/chat/auto",
        json={
            "requirement": "def add(a, b):\n    return a + b",
            "test_code": (
                "from solution import add\n\n\ndef test_add():\n"
                "    assert add(1, 2) == 3\n"
            ),
            "conversation_id": "test_scope_review_code",
            "scope": "review",
        },
    )
    assert review_response.status_code == 200
    review_data = [
        e for e in _sse_events(review_response.text) if e.get("type") == "result"
    ][-1]["data"]
    assert review_data["intent"] == "review"
    assert review_data["final_review"] is not None
    assert "def test_add" in review_data["final_test"]


def test_chat_auto_scope_generate_chat(
    offline, monkeypatch: pytest.MonkeyPatch, client
) -> None:
    """/api/chat/auto 的 generate scope 对普通聊天直接回复。"""
    monkeypatch.setattr(settings, "TEST_MODE", True)
    response = client.post(
        "/api/chat/auto",
        json={
            "requirement": "你好，你能做什么？",
            "conversation_id": "test_scope_generate_chat",
            "scope": "generate",
        },
    )
    assert response.status_code == 200
    data = [e for e in _sse_events(response.text) if e.get("type") == "result"][-1]["data"]
    assert data["intent"] == "chat"
    assert data["chat_reply"].strip()
    assert data["versions"] == []
    assert (
        client.get("/api/conversations/test_scope_generate_chat").json()["mode"]
        == "generate"
    )


def test_result_summary_for_chat_includes_review_items() -> None:
    """上一轮审核结果应压缩成摘要进入后续聊天上下文。"""
    from api.streaming import _result_summary_for_chat

    summary = _result_summary_for_chat(
        {
            "intent": "review",
            "final_review": {
                "passed": False,
                "summary": "发现 1 个主要问题",
                "items": [
                    {
                        "severity": "主要",
                        "view": "logic",
                        "issue_type": "除零风险",
                        "description": "x 为 0 时崩溃",
                    }
                ],
            },
        }
    )
    assert "上一轮代码审核" in summary
    assert "除零风险" in summary
    assert "x 为 0 时崩溃" in summary


def test_frontend_has_two_merged_modes() -> None:
    """前端只保留代码生成与只审核两个入口，并统一经 api.js 走 /api/chat/auto。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    api_js = (root / "web" / "api.js").read_text(encoding="utf-8")
    assert 'data-mode="generate"' in html
    assert 'data-mode="review"' in html
    assert 'data-mode="chat"' not in html
    assert html.count('class="mode-btn') == 2
    assert "/static/api.js" in html
    assert '"/api/chat/auto"' in api_js
    assert "ApiClient.chat.auto" in js
    assert 'scope: "review"' in js
    assert 'scope: "generate"' in js
    assert "fetch(" not in js