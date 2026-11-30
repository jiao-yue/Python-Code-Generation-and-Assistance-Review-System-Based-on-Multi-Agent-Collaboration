"""三视角审核后的第四路：仲裁智能体（冲突检测与裁决）。

设计边界（重要）：
- 只处理 spec/security/logic 三路 LLM 结果之间的冲突，不仲裁静态工具的确定性告警；
- 只有“同一文件、行号相差 ≤1、问题类型/描述足够相似”的候选才会进入冲突组，
  避免把同一行上的两个不同问题错误合并；
- 没有冲突时不调用模型，保持原链路零额外开销；
- 仲裁只能保留/删除候选，不能新增问题，防止凭空造出缺陷。

这一层是论文里的 G5（有仲裁）相对 G4（无仲裁）的增量，也是“multi-agent
不是三次重复调用”的直接体现。
"""

from __future__ import annotations

import re
from typing import Any

from models.chat_schemas import CodeReviewItem
from models.common import Severity

_SEVERITY_RANK = {Severity.BLOCKER: 0, Severity.MAJOR: 1, Severity.MINOR: 2}
_SEVERITY_ALIASES = {
    "阻断": Severity.BLOCKER,
    "blocker": Severity.BLOCKER,
    "critical": Severity.BLOCKER,
    "主要": Severity.MAJOR,
    "major": Severity.MAJOR,
    "high": Severity.MAJOR,
    "次要": Severity.MINOR,
    "minor": Severity.MINOR,
    "medium": Severity.MINOR,
    "low": Severity.MINOR,
}


def normalize_text(text: str) -> str:
    """去掉空白与标点，只保留中英文和数字，便于比较问题类型。"""
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _bigrams(text: str) -> set[str]:
    text = normalize_text(text)[:60]
    if len(text) < 2:
        return {text} if text else set()
    return {text[index : index + 2] for index in range(len(text) - 1)}


def text_similarity(left: str, right: str) -> float:
    """字符二元组 Jaccard 相似度；中文短语的轻量近似，不依赖分词器。"""
    left_set, right_set = _bigrams(left), _bigrams(right)
    if not left_set or not right_set:
        return 0.0
    if normalize_text(left) == normalize_text(right):
        return 1.0
    return len(left_set & right_set) / len(left_set | right_set)


def find_conflict_groups(
    items: list[CodeReviewItem], max_groups: int = 6
) -> list[list[CodeReviewItem]]:
    """找出需要仲裁的候选组。

    条件：来自 LLM（source=llm）、同一文件、行号相差 ≤1，
    且问题类型或描述相似度 ≥0.35；组内至少两个视角，并且严重度或问题类型不一致。
    """
    llm_items = [item for item in items if item.source == "llm" and item.line_no is not None]
    count = len(llm_items)
    parent = list(range(count))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for i in range(count):
        for j in range(i + 1, count):
            left, right = llm_items[i], llm_items[j]
            if (left.file_path or "solution.py") != (right.file_path or "solution.py"):
                continue
            if abs(int(left.line_no) - int(right.line_no)) > 1:
                continue
            similarity = max(
                text_similarity(left.issue_type, right.issue_type),
                text_similarity(left.description, right.description),
            )
            if similarity >= 0.35:
                union(i, j)

    clusters: dict[int, list[CodeReviewItem]] = {}
    for index, item in enumerate(llm_items):
        clusters.setdefault(find(index), []).append(item)

    groups: list[list[CodeReviewItem]] = []
    for cluster in clusters.values():
        if len(cluster) < 2:
            continue
        views = {item.view for item in cluster}
        severities = {item.severity for item in cluster}
        issue_types = {normalize_text(item.issue_type) for item in cluster}
        if len(views) < 2:
            continue
        if len(severities) < 2 and len(issue_types) < 2:
            continue
        groups.append(cluster)

    # 先处理严重度更高、候选更多的组，保证预算花在最需要裁决的地方。
    groups.sort(
        key=lambda group: (
            min(_SEVERITY_RANK.get(item.severity, 9) for item in group),
            -len(group),
            int(group[0].line_no or 0),
        )
    )
    return groups[:max_groups]


def _parse_severity(value: Any) -> Severity | None:
    if not value:
        return None
    return _SEVERITY_ALIASES.get(str(value).strip().lower())


def _fallback_keep(group: list[CodeReviewItem]) -> CodeReviewItem:
    """没有有效裁决时保留最严重、描述最完整的一条。"""
    return sorted(
        group,
        key=lambda item: (
            _SEVERITY_RANK.get(item.severity, 9),
            -len(item.description or ""),
        ),
    )[0]


def apply_arbitration(
    items: list[CodeReviewItem],
    groups: list[list[CodeReviewItem]],
    decisions: list[dict[str, Any]],
) -> list[CodeReviewItem]:
    """按仲裁结果重建问题列表；非法/缺失裁决回退为“保留最严重一条”。"""
    grouped_ids = {id(item) for group in groups for item in group}
    output = [item for item in items if id(item) not in grouped_ids]
    decision_map: dict[int, dict[str, Any]] = {}
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        try:
            decision_map[int(decision.get("group"))] = decision
        except (TypeError, ValueError):
            continue

    for group_index, group in enumerate(groups, start=1):
        decision = decision_map.get(group_index)
        if not decision:
            output.append(_fallback_keep(group))
            continue
        kept = False
        valid_entries = 0
        entries = decision.get("items")
        if not isinstance(entries, list):
            entries = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            action = str(entry.get("action", "")).lower()
            if action not in ("keep", "drop"):
                continue
            valid_entries += 1
            if action != "keep":
                continue
            try:
                index = int(entry.get("index"))
            except (TypeError, ValueError):
                continue
            if not 0 <= index < len(group):
                continue
            severity = _parse_severity(entry.get("severity")) or group[index].severity
            output.append(group[index].model_copy(update={"severity": severity}))
            kept = True
        # 只有“裁决缺失/格式非法”才回退保留最严重项；
        # 若模型明确把整组判为误报（全部 drop），应尊重裁决，不能强行保留。
        if not kept and valid_entries == 0:
            output.append(_fallback_keep(group))
    return output
