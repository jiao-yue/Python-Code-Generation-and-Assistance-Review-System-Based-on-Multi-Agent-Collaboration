"""三视角并行审查与第四路仲裁的单元测试。"""

from __future__ import annotations

from types import SimpleNamespace

from graph.chat_graph import _dedupe_review_items
from models.chat_schemas import CodeReviewItem
from models.common import Severity
from prompts.chat_prompts import arbitration_prompt, review_code_view_prompt
from services.chat.chat_llm import ChatLLMService
from services.review.review_arbiter import apply_arbitration, find_conflict_groups


def test_view_prompt_is_scoped() -> None:
    """单视角提示词只能出现当前视角的审核要求。"""
    system, user = review_code_view_prompt("logic", "def f():\n    return 1", "返回 1", "")
    assert "本次只审核 logic" in system
    assert "security：" not in system
    assert "spec：" not in system
    assert "本次只输出 logic" in user


def test_dedupe_keeps_higher_severity() -> None:
    """同一行同一类型被多个视角报出时，保留更严重的一条。"""
    minor = CodeReviewItem(
        view="spec",
        severity=Severity.MINOR,
        line_no=3,
        issue_type="缺少类型注解",
        description="短描述",
        source="llm",
    )
    blocker = CodeReviewItem(
        view="logic",
        severity=Severity.BLOCKER,
        line_no=3,
        issue_type="缺少类型注解",
        description="长描述：参数为 None 时会崩溃",
        source="llm",
    )
    merged = _dedupe_review_items([minor, blocker])
    assert len(merged) == 1
    assert merged[0].severity == Severity.BLOCKER


def test_review_code_view_forces_view(monkeypatch) -> None:
    """模型返回错误 view 时，以本次请求视角为准。"""
    from services.chat.chat_llm import ChatLLMService

    service = ChatLLMService()
    monkeypatch.setattr(
        service,
        "_chat_json",
        lambda _system, _user: {
            "items": [
                {
                    "view": "spec",
                    "severity": "high",
                    "line_no": 2,
                    "issue_type": "空值",
                    "description": "None 会崩溃",
                    "suggestion": "加判空",
                    "confidence": 0.9,
                }
            ],
            "summary": "ok",
        },
    )
    items = service.review_code_view("logic", "def f(x):\n    return x + 1", "加法")
    assert len(items) == 1
    assert items[0].view == "logic"
    assert items[0].source == "llm"


def _item(
    view: str,
    severity: Severity,
    line: int,
    issue_type: str = "空列表未处理",
    description: str = "空列表会触发除零",
) -> CodeReviewItem:
    return CodeReviewItem(
        view=view,
        severity=severity,
        line_no=line,
        issue_type=issue_type,
        description=description,
        suggestion="加空列表守卫",
        source="llm",
    )


def test_conflict_group_requires_cross_view_and_severity_gap() -> None:
    """只有跨视角、同一处代码且严重度不一致时才进入仲裁。"""
    spec = _item("spec", Severity.MINOR, 3)
    logic = _item("logic", Severity.BLOCKER, 3)
    security = _item("security", Severity.BLOCKER, 5, "未处理空列表", "空输入会崩溃")
    groups = find_conflict_groups([spec, logic, security])
    assert len(groups) == 1
    assert {item.view for item in groups[0]} == {"spec", "logic"}

    # 只有一个视角时，即使同一行有多条也不构成“跨视角冲突”。
    assert find_conflict_groups([spec, _item("spec", Severity.MAJOR, 3)]) == []


def test_arbitration_drops_duplicate_and_keeps_chosen_item() -> None:
    """仲裁可以删除重复项，并按裁决覆盖严重度。"""
    spec = _item("spec", Severity.MINOR, 3)
    logic = _item("logic", Severity.MAJOR, 3)
    groups = find_conflict_groups([spec, logic])
    result = apply_arbitration(
        [spec, logic],
        groups,
        [
            {
                "group": 1,
                "items": [
                    {"index": 1, "action": "keep", "severity": "阻断", "reason": "确有除零"},
                    {"index": 0, "action": "drop", "reason": "重复"},
                ],
            }
        ],
    )
    assert len(result) == 1
    assert result[0].view == "logic"
    assert result[0].severity == Severity.BLOCKER


def test_arbitration_can_drop_whole_group() -> None:
    """整组被判定为误报时允许全部删除，这是降低 FPR 的关键能力。"""
    spec = _item("spec", Severity.MINOR, 3, "命名不规范", "变量名过短")
    logic = _item("logic", Severity.MAJOR, 3, "命名不规范", "变量名过短")
    groups = find_conflict_groups([spec, logic])
    result = apply_arbitration(
        [spec, logic],
        groups,
        [
            {
                "group": 1,
                "items": [
                    {"index": 0, "action": "drop", "reason": "纯风格偏好"},
                    {"index": 1, "action": "drop", "reason": "无代码证据"},
                ],
            }
        ],
    )
    assert result == []


def test_arbitration_falls_back_when_decision_malformed() -> None:
    """模型返回非法裁决时，保留原候选里最严重的一条，不能丢光问题。"""
    spec = _item("spec", Severity.MINOR, 3)
    logic = _item("logic", Severity.MAJOR, 3)
    groups = find_conflict_groups([spec, logic])
    result = apply_arbitration([spec, logic], groups, [{"group": 1, "items": "bad"}])
    assert len(result) == 1
    assert result[0].view == "logic"


def test_arbitrate_review_skips_model_without_conflict() -> None:
    """无冲突时零额外调用，保证主链路不为仲裁付出成本。"""
    fake = SimpleNamespace(
        offline=False,
        _chat_json=lambda *_args: (_ for _ in ()).throw(AssertionError("不应调用模型")),
    )
    items = [_item("logic", Severity.MAJOR, 3)]
    result, used = ChatLLMService.arbitrate_review(fake, items, "def f():\n    return 1", "返回 1")
    assert used is False
    assert result == items


def test_arbitrate_review_merges_conflict() -> None:
    """有冲突时调用一次仲裁，并返回合并后的问题列表。"""
    fake = SimpleNamespace(
        offline=False,
        _chat_json=lambda *_args: {
            "decisions": [
                {
                    "group": 1,
                    "items": [
                        {"index": 1, "action": "keep", "severity": "主要"},
                        {"index": 0, "action": "drop"},
                    ],
                }
            ]
        },
    )
    items = [_item("spec", Severity.MINOR, 3), _item("logic", Severity.MAJOR, 3)]
    result, used = ChatLLMService.arbitrate_review(fake, items, "def f():\n    return 1", "返回 1")
    assert used is True
    assert len(result) == 1
    assert result[0].view == "logic"


def test_arbitration_prompt_contains_numbered_code_and_groups() -> None:
    """提示词必须带行号与分组索引，否则模型无法定位裁决对象。"""
    spec = _item("spec", Severity.MINOR, 2)
    logic = _item("logic", Severity.MAJOR, 2)
    groups = find_conflict_groups([spec, logic])
    system, user = arbitration_prompt("def f():\n    return 1", "返回 1", groups)
    assert "仲裁智能体" in system
    assert "decisions" in system
    assert "   2|     return 1" in user
    assert '"group": 1' in user
