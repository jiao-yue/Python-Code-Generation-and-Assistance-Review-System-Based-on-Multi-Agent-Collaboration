"""
提示词模板（few-shot 示例模式，按真实研发项目的工程量设计）。

每个环节都提供一个“构建函数”，返回 (system, user) 两条文本：
    - system：角色 + 工程规则 + 一个完整的“输入 → 期望 JSON”示例；
    - user  ：本次真正要处理的数据。

设计原则：
1. 需求确认阶段先判断“能否直接开工”，只有会改变实现的歧义才提问，最多 3 条；
   能按工程惯例合理假设的写入 assumptions，避免用琐碎问题打断用户。
2. 生成阶段按需求契约逐条落地：类型注解、docstring、入参校验、边界处理、可执行测试。
3. 审核阶段以验收标准为基准，问题必须可定位、可复现、可修复，同一根因只报一次。
4. 修复阶段只改根因、保持公开接口不变，并补回归测试，禁止删断言换通过。
"""

from __future__ import annotations

import json
from typing import Any

from models.chat_schemas import CodeReviewItem, ConfirmedRequirement, ProjectFile, RagHit
from models.common import LANGUAGE_LABELS


def _pretty(obj: Any) -> str:
    """把 Python 对象转成带缩进、保留中文的 JSON 文本，方便嵌进提示词当示例。"""
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _knowledge_block(hits: list[RagHit] | None, max_chars: int = 600) -> str:
    """把 RAG 检索命中的知识片段渲染成提示词段落（无命中时返回空串）。"""
    if not hits:
        return ""
    lines = ["【知识库命中条目】（按相关度排序，来自本项目规范知识库）"]
    for index, hit in enumerate(hits, start=1):
        snippet = " ".join(hit.content.split())
        if len(snippet) > max_chars:
            snippet = snippet[:max_chars] + "…"
        lines.append(f"[{index}] {hit.doc} · {hit.section}（相关度 {hit.score:.0%}）\n{snippet}")
    return "\n".join(lines)


def _answers_block(pairs: list[dict[str, str]]) -> str:
    """把用户对澄清问题的回答渲染成“问题 → 回答”列表。"""
    return "\n".join(
        f"- 问题：{pair.get('question', '').strip()}\n  回答：{pair.get('answer', '').strip()}"
        for pair in pairs
        if pair.get("answer", "").strip()
    )


# ===========================================================================
# 环节 1：需求确认
# ===========================================================================
_CONFIRM_EXAMPLE_INPUT = "写一个函数求数字列表的平均值，空列表的时候返回 0"

_CONFIRM_EXAMPLE_OUTPUT = {
    "title": "数字列表平均值计算",
    "function_name": "average_of_numbers",
    "restated_requirement": (
        "实现 average_of_numbers(numbers)，计算数字序列的算术平均值；"
        "numbers 为 None 或空列表时返回 0.0；元素含非数字时抛出 TypeError。"
    ),
    "inputs": ["numbers: Sequence[int | float] | None —— 待计算的数字序列"],
    "outputs": "float —— 算术平均值；None 或空序列返回 0.0",
    "edge_cases": [
        "numbers 为 None",
        "numbers 为空列表",
        "numbers 只有一个元素",
        "numbers 含负数",
        "numbers 含非数字元素",
    ],
    "constraints": [
        "仅使用 Python 标准库",
        "禁用 eval/exec",
        "不修改入参",
        "时间复杂度 O(n)",
    ],
    "acceptance_criteria": [
        "average_of_numbers([1, 2, 3]) == 2.0",
        "average_of_numbers([]) == 0.0",
        "average_of_numbers(None) == 0.0",
        "average_of_numbers([1, 'a']) 抛出 TypeError",
    ],
    "assumptions": [
        "调用方传入的是可重复遍历的序列，而不是一次性生成器",
        "结果统一按 float 返回",
    ],
    "questions": [],
    "language": "python",
    "project_name": "",
    "project_type": "function",
    "file_hints": [],
}



def confirm_requirement_prompt(raw_text: str) -> tuple[str, str]:
    """需求确认环节的 (system, user)。"""
    system = (
        "你是资深软件工程师兼需求分析师，负责把用户需求整理成可直接实现、"
        "可验收的需求契约。只输出一个 JSON 对象，不要输出解释性文字。\n"
        "工作方法：\n"
        "1. 先判断需求是否足以开工：目标语言、功能目标、输入类型与范围、输出、"
        "边界、约束、验收标准；\n"
        "2. 语言必须落在 python / java / c / html 四者之一；HTML 可包含 CSS 与 JavaScript；\n"
        "3. 单函数、算法题写 project_type=function；网页、网站、管理系统、应用、游戏、"
        "或需要多个文件才能运行的需求写 project_type=project；\n"
        "4. project_type=project 时，project_name 用简短英文/拼音工程名，file_hints 写出"
        "必须包含的文件（如 index.html、styles.css、app.js、src/Main.java、main.c）；\n"
        "5. 能按工程惯例合理假设且不改变核心行为的，写入 assumptions，不打断用户；\n"
        "6. 只有会改变实现结果的歧义才提问，最多 3 条，且每条都能用一句话回答；\n"
        "7. edge_cases 至少覆盖 None/空输入、非法类型、数值/序列边界四类；\n"
        "8. acceptance_criteria 必须可执行、可断言，写成“函数/页面/命令(输入) 等于/抛出 预期”；\n"
        "9. constraints 写明依赖范围、性能要求、禁用项与兼容性要求。\n\n"
        "必须提问的典型情况：\n"
        "- 需要用户明确选择语言，且两种语言都合理（例如只说“写一个管理系统”）；\n"
        "- 输入是字符串、数字列表还是文件路径，会直接改变实现方式；\n"
        "- 非法输入应抛异常还是返回默认值，需求未说明且两种都合理；\n"
        "- 用户指定了第三方库或运行环境，但缺少版本/平台等必要信息。\n"
        "不要提问的情况：函数命名、注释风格、常规边界处理，"
        "这些按工程惯例决定并写进 assumptions。\n\n"
        "请严格参照下面示例的 JSON 字段与详尽程度作答。\n"
        "【示例输入】\n"
        f"{_CONFIRM_EXAMPLE_INPUT}\n"
        "【示例输出】\n"
        f"{_pretty(_CONFIRM_EXAMPLE_OUTPUT)}"
    )
    user = f"用户原始需求：\n{raw_text}\n\n请输出与示例结构完全一致的 JSON。"
    return system, user


# ===========================================================================
# 环节 1.5：用户补充回答后，合并需求
# ===========================================================================
def refine_requirement_prompt(
    raw_text: str,
    confirmed: ConfirmedRequirement,
    answers: list[dict[str, str]],
) -> tuple[str, str]:
    """把用户对澄清问题的回答合并进已确认需求，返回同样的 JSON 结构。"""
    system = (
        "你是资深软件工程师兼需求分析师。用户已经回答了需求澄清问题，"
        "请把回答合并进需求契约，只输出一个 JSON 对象。规则：\n"
        "1. 保持字段结构与输入完全一致，不要新增字段；\n"
        "2. 回答改变的行为要同步更新 language、project_type、file_hints、restated_requirement、"
        "inputs、outputs、edge_cases、acceptance_criteria；\n"
        "3. 已解决的疑问从 questions 中删除；仍有未解决且影响实现的疑问才保留；\n"
        "4. 不臆造用户没有表达的需求，不确定的仍写进 assumptions。\n\n"
        "请参照下面示例的字段与详尽程度作答。\n"
        "【示例输出】\n"
        f"{_pretty(_CONFIRM_EXAMPLE_OUTPUT)}"
    )
    user = (
        f"原始需求：\n{raw_text}\n\n"
        f"上一版需求契约：\n{_pretty(confirmed.model_dump())}\n\n"
        f"用户补充回答：\n{_answers_block(answers)}\n\n"
        "请输出合并后的完整需求 JSON。"
    )
    return system, user


# ===========================================================================
# 环节 2：代码生成
# ===========================================================================
_GENERATE_EXAMPLE_OUTPUT = {
    "solution_code": (
        "from collections.abc import Sequence\n\n\n"
        "def average_of_numbers(numbers: Sequence[float] | None) -> float:\n"
        '    """计算数字序列的算术平均值。\n\n'
        "    :param numbers: 数字序列；None 或空序列视为没有数据\n"
        "    :return: 算术平均值；没有数据时返回 0.0\n"
        '    """\n'
        "    if numbers is None or len(numbers) == 0:\n"
        "        return 0.0\n"
        "    for value in numbers:\n"
        "        if isinstance(value, bool) or not isinstance(value, (int, float)):\n"
        "            raise TypeError(f'元素必须是数字，实际为 {type(value).__name__}')\n"
        "    return float(sum(numbers) / len(numbers))\n"
    ),
    "test_code": (
        "import pytest\n\n"
        "from solution import average_of_numbers\n\n\n"
        "def test_normal_sequence() -> None:\n"
        "    assert average_of_numbers([1, 2, 3]) == 2.0\n\n\n"
        "def test_empty_list() -> None:\n"
        "    assert average_of_numbers([]) == 0.0\n\n\n"
        "def test_none_input() -> None:\n"
        "    assert average_of_numbers(None) == 0.0\n\n\n"
        "def test_single_element() -> None:\n"
        "    assert average_of_numbers([5]) == 5.0\n\n\n"
        "def test_negative_numbers() -> None:\n"
        "    assert average_of_numbers([-2, -4]) == -3.0\n\n\n"
        "def test_invalid_element_raises() -> None:\n"
        "    with pytest.raises(TypeError):\n"
        "        average_of_numbers([1, 'a'])\n"
    ),
}


def generate_solution_prompt(
    confirmed: ConfirmedRequirement, knowledge_hits: list[RagHit] | None = None
) -> tuple[str, str]:
    """代码生成环节的 (system, user)；knowledge_hits 为 RAG 检索到的规范条目。"""
    knowledge_block = _knowledge_block(knowledge_hits)
    knowledge_rule = (
        f"6. 下面这些规范是本次检索到的相关条款，写代码与测试时必须遵守：\n{knowledge_block}\n"
        if knowledge_block
        else ""
    )
    system = (
        "你是资深 Python 工程师，按需求契约实现代码并配套可执行测试，只输出一个 JSON 对象。\n"
        "工程要求：\n"
        "1. 函数名与 function_name 完全一致，签名覆盖 inputs 中的参数与类型；\n"
        "2. 为公开函数写 docstring（参数含义、返回值、可能抛出的异常），添加类型注解；\n"
        "3. 入参先校验：None、空输入、类型错误、数值/序列边界，按 edge_cases 逐条处理；\n"
        "4. 不用可变对象作默认参数，不修改入参，不读写全局状态，不打印调试输出；\n"
        "5. 除需求明确要求，不访问网络、文件、数据库或执行系统命令；不使用 eval/exec；\n"
        "6. 测试覆盖正常路径、每个 edge_case 与验收标准；异常用 pytest.raises(具体类型)；\n"
        "7. 测试通过 'from solution import 函数名' 导入，不 mock 被测函数，不依赖时间/随机/网络。\n"
        + knowledge_rule
        + "\n【示例使用规则】示例只演示 JSON 字段、代码粒度与测试覆盖方式；"
        "禁止照搬示例中的函数名、参数名、业务场景和边界条件，"
        "必须按本次需求契约重新实现。\n"
        "请严格参照下面示例的 JSON 结构、代码风格与测试覆盖度作答。\n"
        "【示例输出】\n"
        f"{_pretty(_GENERATE_EXAMPLE_OUTPUT)}"
    )
    user = (
        "本次需求契约如下，请输出包含 solution_code 与 test_code 两个字段的 JSON。"
        "代码中不要出现 markdown 围栏，测试必须可直接运行：\n"
        f"{_pretty(confirmed.model_dump())}"
    )
    return system, user


# ===========================================================================
# 环节 3：代码审核
# ===========================================================================
_REVIEW_EXAMPLE_INPUT_CODE = (
    "from collections.abc import Sequence\n\n\n"
    "def average_of_numbers(numbers: Sequence[float] | None) -> float:\n"
    "    if not numbers:\n"
    "        return 0\n"
    "    return sum(numbers) / len(numbers)\n"
)

_REVIEW_EXAMPLE_OUTPUT = {
    "items": [
        {
            "view": "logic",
            "severity": "high",
            "line_no": 6,
            "issue_type": "空输入与类型未校验",
            "description": (
                "numbers 为 None 时被 `if not numbers` 当作空值返回 0，但需求要求返回 0.0；"
                "当传入字符串时会按字符求和并抛出 TypeError，错误信息不可读。"
            ),
            "suggestion": (
                "在函数开头显式判断 `numbers is None or len(numbers) == 0`，"
                "并逐个校验元素类型，非数字时抛出 TypeError。"
            ),
            "confidence": 0.95,
        },
        {
            "view": "spec",
            "severity": "medium",
            "line_no": 4,
            "issue_type": "缺少返回类型契约",
            "description": (
                "空输入返回 int 0，正常路径返回 float，返回值类型不稳定，"
                "与 outputs 声明的 float 不一致。"
            ),
            "suggestion": "统一返回 float，空输入写 `return 0.0`。",
            "confidence": 0.9,
        },
    ],
    "summary": "发现 1 个主要问题与 1 个次要问题：输入契约与返回类型不符合需求，需修复后重测。",
}


_REVIEW_VIEW_INSTRUCTIONS: dict[str, str] = {
    "spec": (
        "spec：PEP8、命名、类型注解、docstring、重复代码与可维护性；"
        "只关注代码规范与可读性，不把算法正确性问题重复报到本视角。"
    ),
    "security": (
        "security：eval/exec、注入、反序列化、密钥泄露、异常信息泄露、"
        "不安全文件/网络操作；只关注可被利用的安全风险。"
    ),
    "logic": (
        "logic：需求与验收标准是否满足、边界/空值/类型处理、算法正确性、"
        "返回值契约；只关注功能正确性与契约一致性。"
    ),
}


def _review_system(
    view_instruction: str,
    knowledge_section: str,
    criteria_block: str,
) -> str:
    """三视角审查共用的 system 提示词。

    串行审查传入全部视角说明；并行审查每次只传入一个视角说明，
    其余规则、few-shot 示例和输出格式保持一致。
    """
    return (
        "你是严格的 Python 代码审核专家，以独立上下文审核实现与测试，只输出一个 JSON 对象。\n"
        "审核视角：\n"
        f"- {view_instruction}\n"
        "报告规则：\n"
        "1. 每条问题必须给出真实 line_no、触发条件、后果与可执行的修改建议；\n"
        "2. 同一根因只报一次，不重复罗列表面现象；\n"
        "3. severity 口径：critical=安全风险或必然崩溃；high=功能错误或关键边界缺失；"
        "medium=可维护性/契约不一致；low=风格细节；\n"
        "4. 只报有证据的问题，不猜测；纯风格偏好不报，除非违反 PEP8；\n"
        "5. 每条给出 0~1 的 confidence，把握不足 0.6 的不输出；没有问题时 items 为空数组。\n"
        + knowledge_section
        + criteria_block
        + "\n请参照下面示例的 JSON 结构与问题粒度作答。\n"
        "【示例代码】\n"
        f"{_REVIEW_EXAMPLE_INPUT_CODE}\n"
        "【示例输出】\n"
        f"{_pretty(_REVIEW_EXAMPLE_OUTPUT)}\n"
        "代码完全符合需求时，输出形如："
        + _pretty(
            {"items": [], "summary": "实现与测试均满足需求契约与验收标准，未发现阻断或主要问题。"}
        )
    )


def review_code_prompt(
    solution_code: str,
    requirement: str,
    test_code: str,
    knowledge_hits: list[RagHit] | None = None,
    acceptance_criteria: list[str] | None = None,
) -> tuple[str, str]:
    """代码审核环节的 (system, user)；knowledge_hits 为 RAG 检索到的规范条目。"""
    knowledge_block = _knowledge_block(knowledge_hits)
    knowledge_section = (
        f"审核时以下面的知识库条款作为判定依据：\n{knowledge_block}\n" if knowledge_block else ""
    )
    criteria_block = ""
    if acceptance_criteria:
        criteria_block = (
            "【验收标准（逐条核对，未满足的必须报出）】\n"
            + "\n".join(f"- {item}" for item in acceptance_criteria)
            + "\n"
        )
    system = _review_system(
        "\n- ".join(_REVIEW_VIEW_INSTRUCTIONS.values()),
        knowledge_section,
        criteria_block,
    )
    user = (
        f"需求：\n{requirement}\n\n"
        f"待审核代码：\n{solution_code}\n\n"
        f"测试代码：\n{test_code or '（无）'}\n\n"
        "请输出包含 items 与 summary 两个字段的 JSON。"
    )
    return system, user


def review_code_view_prompt(
    view: str,
    solution_code: str,
    requirement: str,
    test_code: str,
    knowledge_hits: list[RagHit] | None = None,
    acceptance_criteria: list[str] | None = None,
) -> tuple[str, str]:
    """单视角审查提示词。

    view 必须是 spec/security/logic 之一。每次调用只负责一个视角，
    由上层并行执行后再按“同文件同行号同类型”去重合并。
    """
    if view not in _REVIEW_VIEW_INSTRUCTIONS:
        raise ValueError(f"不支持的审核视角：{view}")
    knowledge_block = _knowledge_block(knowledge_hits)
    knowledge_section = (
        f"审核时以下面的知识库条款作为判定依据：\n{knowledge_block}\n" if knowledge_block else ""
    )
    criteria_block = ""
    if acceptance_criteria:
        criteria_block = (
            "【验收标准（逐条核对，未满足的必须报出）】\n"
            + "\n".join(f"- {item}" for item in acceptance_criteria)
            + "\n"
        )
    system = _review_system(
        f"本次只审核 {view} 视角，不要输出其他视角的问题。\n"
        f"- {_REVIEW_VIEW_INSTRUCTIONS[view]}",
        knowledge_section,
        criteria_block,
    )
    user = (
        f"需求：\n{requirement}\n\n"
        f"待审核代码：\n{solution_code}\n\n"
        f"测试代码：\n{test_code or '（无）'}\n\n"
        f"本次只输出 {view} 视角的问题，仍使用 items 与 summary 两个字段。"
    )
    return system, user


# ---------------------------------------------------------------------------
# 环节 3.5：冲突仲裁（第四路智能体）
# ---------------------------------------------------------------------------
_ARBITRATION_EXAMPLE = {
    "decisions": [
        {
            "group": 1,
            "items": [
                {
                    "index": 0,
                    "action": "keep",
                    "severity": "主要",
                    "reason": "代码确实未处理空列表",
                },
                {"index": 1, "action": "drop", "reason": "与 index=0 是同一根因，重复"},
            ],
        },
        {
            "group": 2,
            "items": [
                {"index": 0, "action": "drop", "reason": "纯命名偏好，PEP8 未强制"},
                {"index": 1, "action": "drop", "reason": "无代码证据，属于猜测"},
            ],
        },
    ]
}


def arbitration_prompt(
    solution_code: str,
    requirement: str,
    groups: list[list[CodeReviewItem]],
) -> tuple[str, str]:
    """构造仲裁提示词：带行号代码 + 冲突候选，要求逐条裁决。"""
    numbered_code = "\n".join(
        f"{index:4d}| {line}" for index, line in enumerate(solution_code.splitlines(), start=1)
    )
    candidates = [
        {
            "group": group_index,
            "items": [
                {
                    "index": item_index,
                    "view": item.view,
                    "severity": item.severity.value,
                    "line_no": item.line_no,
                    "issue_type": item.issue_type,
                    "description": item.description,
                    "suggestion": item.suggestion,
                }
                for item_index, item in enumerate(group)
            ],
        }
        for group_index, group in enumerate(groups, start=1)
    ]
    system = (
        "你是多智能体代码审核链路中的仲裁智能体（第四路，独立上下文）。\n"
        "spec、security、logic 三个视角已分别给出候选问题，你的职责是交叉验证并裁决冲突，"
        "不新增任何问题。\n"
        "裁决规则：\n"
        "1. 逐组核对带行号代码与需求，只保留有真实代码证据的问题；\n"
        "2. 同一根因被多个视角重复报出时，保留最准确的一条，其余 drop；\n"
        "3. 纯风格偏好、无证据的猜测、与需求无关的建议一律 drop；\n"
        "4. 安全问题（eval/exec、注入、反序列化、密钥泄露、路径穿越等）只要有证据，"
        "不得 drop，也不得降为次要；\n"
        "5. severity 只能取“阻断/主要/次要”；每组至少保留一条真实问题，"
        "整组都是误报时才可全部 drop；\n"
        "6. 只输出 JSON 对象，字段为 decisions；不要解释、不要 Markdown。\n"
        "请参照示例的输出结构与裁决粒度作答。\n"
        "【示例输出】\n"
        f"{_pretty(_ARBITRATION_EXAMPLE)}"
    )
    user = (
        f"需求：\n{requirement}\n\n"
        f"带行号代码：\n{numbered_code}\n\n"
        f"冲突候选：\n{_pretty(candidates)}\n\n"
        "请输出 decisions JSON。"
    )
    return system, user


# ===========================================================================
# 环节 4：定向修复
# ===========================================================================
_FIX_EXAMPLE_ORIGINAL = (
    "def average_of_numbers(numbers):\n    total = sum(numbers)\n    return total / len(numbers)\n"
)
_FIX_EXAMPLE_ISSUES = (
    "行2 [logic/high] 缺失边界守卫：空列表会导致 ZeroDivisionError，None 会在 sum 中报 TypeError。"
    "建议：开头加 `if numbers is None or len(numbers) == 0: return 0.0`"
)
_FIX_EXAMPLE_OUTPUT = {
    "solution_code": (
        "from collections.abc import Sequence\n\n\n"
        "def average_of_numbers(numbers: Sequence[float] | None) -> float:\n"
        '    """计算数字序列的平均值，空输入返回 0.0。"""\n'
        "    if numbers is None or len(numbers) == 0:\n"
        "        return 0.0\n"
        "    return float(sum(numbers) / len(numbers))\n"
    ),
    "test_code": (
        "from solution import average_of_numbers\n\n\n"
        "def test_empty_list() -> None:\n"
        "    assert average_of_numbers([]) == 0.0\n\n\n"
        "def test_none_input() -> None:\n"
        "    assert average_of_numbers(None) == 0.0\n\n\n"
        "def test_normal() -> None:\n"
        "    assert average_of_numbers([1, 2, 3]) == 2.0\n"
    ),
}


def fix_code_prompt(
    solution_code: str, test_code: str, issue_lines: list[str], confirmed: ConfirmedRequirement
) -> tuple[str, str]:
    """定向修复环节的 (system, user)。"""
    system = (
        "你是负责缺陷修复的 Python 工程师，只输出一个 JSON 对象。规则：\n"
        "1. 只针对列出的问题修根因，做最小化修改，禁止顺手重构无关代码；\n"
        "2. 函数名、参数签名与公开行为保持不变，继续满足全部边界与约束；\n"
        "3. 若缺陷源于测试缺失或断言错误，修正 test_code，并补一个能复现该缺陷的回归用例；\n"
        "4. 禁止删除或放宽已有断言来让测试通过；\n"
        "5. 输出完整可运行代码，不要输出 diff 或省略号。\n\n"
        "请参照下面示例，体会“只改必要部分 + 补回归测试”的修复方式。\n"
        "【示例原代码】\n"
        f"{_FIX_EXAMPLE_ORIGINAL}\n"
        "【示例待修复问题】\n"
        f"{_FIX_EXAMPLE_ISSUES}\n"
        "【示例输出】\n"
        f"{_pretty(_FIX_EXAMPLE_OUTPUT)}"
    )
    user = (
        f"必须保持的函数名：{confirmed.function_name}\n"
        f"当前代码：\n{solution_code}\n\n"
        f"当前测试：\n{test_code or '（无）'}\n\n"
        "待修复问题：\n"
        + "\n".join(issue_lines)
        + "\n\n请输出包含 solution_code 与 test_code 两个字段的 JSON。"
    )
    return system, user


# ===========================================================================
# 环节 5：多文件项目生成 / 审核 / 修复
# ===========================================================================
_PROJECT_EXAMPLE_OUTPUT = {
    "project_name": "price_calculator",
    "language": "html",
    "entry_file": "index.html",
    "run_command": "直接用浏览器打开 index.html",
    "notes": "纯静态页面，无外部依赖；index.html 引入 styles.css 与 app.js。",
    "files": [
        {
            "path": "index.html",
            "role": "source",
            "content": (
                "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n"
                "  <meta charset=\"UTF-8\">\n  <title>价格计算器</title>\n"
                "  <link rel=\"stylesheet\" href=\"styles.css\">\n</head>\n<body>\n"
                "  <main class=\"card\">\n    <h1>价格计算器</h1>\n"
                "    <label>单价 <input id=\"price\" type=\"number\" value=\"100\"></label>\n"
                "    <label>数量 <input id=\"count\" type=\"number\" value=\"1\"></label>\n"
                "    <button id=\"calc\">计算</button>\n    <p id=\"result\">合计：0 元</p>\n"
                "  </main>\n  <script src=\"app.js\"></script>\n</body>\n</html>"
            ),
        },
        {
            "path": "styles.css",
            "role": "style",
            "content": (
                "body { margin: 0; display: grid; place-items: center; min-height: 100vh; "
                "font-family: sans-serif; background: #f5f6f8; }\n"
                ".card { width: 320px; padding: 24px; background: #fff; border-radius: 8px; }\n"
                "label { display: block; margin: 12px 0; }\n"
                "#result { font-weight: bold; }"
            ),
        },
        {
            "path": "app.js",
            "role": "script",
            "content": (
                "const price = document.getElementById('price');\n"
                "const count = document.getElementById('count');\n"
                "document.getElementById('calc').addEventListener('click', () => {\n"
                "  const total = Number(price.value) * Number(count.value);\n"
                "  document.getElementById('result').textContent = `合计：${total} 元`;\n"
                "});"
            ),
        },
        {
            "path": "README.md",
            "role": "document",
            "content": "# 价格计算器\n\n直接用浏览器打开 index.html。",
        },
    ],
}


def _files_block(files: list[ProjectFile], numbered: bool = True) -> str:
    """把多文件项目渲染成带文件边界的提示词文本。"""
    parts: list[str] = []
    for item in files:
        body = item.content or ""
        if numbered:
            lines = body.splitlines()
            body = "\n".join(f"{index:>4} | {line}" for index, line in enumerate(lines, 1))
        parts.append(f"===== FILE: {item.path} (role={item.role}) =====\n{body}")
    return "\n\n".join(parts)


def generate_project_prompt(
    confirmed: ConfirmedRequirement, knowledge_hits: list[RagHit] | None = None
) -> tuple[str, str]:
    """多文件项目生成提示词：一次返回完整可运行工程。"""
    knowledge_block = _knowledge_block(knowledge_hits)
    knowledge_rule = (
        f"\n本次检索到的规范条款，生成时必须遵守：\n{knowledge_block}\n" if knowledge_block else ""
    )
    system = (
        "你是资深全栈工程师，负责一次性生成完整、可运行、无占位符的小型项目，"
        "只输出一个 JSON 对象。\n"
        "输出结构：project_name、language、entry_file、run_command、notes、files。\n"
        "files 是数组，每项包含 path、role、content；path 为项目内相对路径，"
        "禁止绝对路径、盘符和 ../；content 为完整文件内容，禁止 diff、省略号、TODO。\n"
        "硬性要求：\n"
        "1. 所有代码必须完整、可直接运行；文件之间 import/require/link 路径必须一致；\n"
        "2. 至少包含入口文件、实现文件和 README.md；README 写清构建与运行命令；\n"
        "3. 不依赖网络、数据库、密钥或第三方付费服务；前端不得引用 CDN 外链；\n"
        "4. 语言规则：\n"
        "   - html：index.html + styles.css + app.js 分文件；使用原生 DOM，页面可直接打开；\n"
        "   - java：纯 JDK 17，不用 Maven/Gradle；package 与目录一致，提供可编译的 main；\n"
        "   - c：C11，源文件与头文件分离；头文件加 include guard；提供 main.c；\n"
        "   - python：仅标准库；按模块拆分；测试放 tests/test_*.py，使用 pytest；\n"
        "5. 文件数量控制在 4~12 个，按功能拆分，不堆砌空文件；\n"
        "6. 代码中的中文注释与界面文案使用 UTF-8；不要输出 markdown 围栏；\n"
        "7. run_command 必须与本机工具匹配：Java 用 javac/java，C 用 gcc，HTML 用浏览器打开。"
        + knowledge_rule
        + "\n【示例只演示 JSON 字段与文件拆分粒度，禁止照搬业务场景】\n"
        + _pretty(_PROJECT_EXAMPLE_OUTPUT)
    )
    user = (
        "请按下面的需求契约生成完整项目，输出单一 JSON 对象：\n"
        f"{_pretty(confirmed.model_dump())}\n\n"
        "再次强调：files 中每个 content 必须是完整文件，不能只给片段；"
        "必须能在本地按 run_command 运行。"
    )
    return system, user


_PROJECT_REVIEW_VIEW_RULES = {
    "spec": "spec：语言规范、命名、类型/接口契约、注释与文档、模块划分、重复代码。",
    "security": (
        "security：注入、路径穿越、密钥泄露、危险反序列化、XSS、命令执行、"
        "不安全的文件/网络操作。"
    ),
    "logic": (
        "logic：功能是否正确、边界/空值/非法输入、文件间调用是否一致、"
        "入口与运行命令是否真的可用。"
    ),
}


def _project_review_system(
    view_rule: str,
    language: str,
    knowledge_section: str,
    criteria_block: str,
) -> str:
    """多文件项目审查的 system 提示词。"""
    return (
        f"你是严格的 {language} 项目代码审核专家，以独立上下文审核完整多文件工程，"
        "只输出一个 JSON 对象。\n"
        f"审核视角：{view_rule}\n"
        "报告规则：\n"
        "1. 每条问题必须给出 file_path（必须与输入文件路径完全一致）、真实 line_no、"
        "触发条件、后果与可执行修改建议；\n"
        "2. 同一根因只报一次，不跨文件重复罗列；\n"
        "3. severity：critical=安全风险或必然崩溃；high=功能错误/关键边界缺失；"
        "medium=契约或可维护性问题；low=风格细节；\n"
        "4. 只报有证据的问题，不猜测；没有问题时 items 为空数组；\n"
        "5. 每条给出 0~1 的 confidence，把握不足 0.6 不输出；\n"
        "6. 必须检查文件之间的引用路径、入口文件与 run_command 是否一致。\n"
        + knowledge_section
        + criteria_block
        + '\n请参照示例的 JSON 结构，items 中每条必须包含 file_path。\n'
        '【示例输出】\n'
        + _pretty(
            {
                "items": [
                    {
                        "view": "logic",
                        "severity": "high",
                        "file_path": "app.js",
                        "line_no": 3,
                        "issue_type": "入口元素不存在",
                        "description": (
                            "脚本读取 #calc，但 index.html 中没有该元素，点击逻辑不会绑定。"
                        ),
                        "suggestion": (
                            "在 index.html 的按钮上添加 id=\"calc\"，"
                            "或在脚本中改用实际存在的选择器。"
                        ),
                        "confidence": 0.95,
                    }
                ],
                "summary": "发现 1 个主要问题：DOM 选择器与页面结构不一致。",
            }
        )
        + '\n代码完全满足需求时输出：'
        + _pretty({"items": [], "summary": "项目结构、功能与运行方式均满足需求。"})
    )


def review_project_prompt(
    files: list[ProjectFile],
    requirement: str,
    language: str,
    knowledge_hits: list[RagHit] | None = None,
    acceptance_criteria: list[str] | None = None,
) -> tuple[str, str]:
    """多文件项目三视角合并审查的 (system, user)。"""
    knowledge_block = _knowledge_block(knowledge_hits)
    knowledge_section = (
        f"审核依据（知识库条款）：\n{knowledge_block}\n" if knowledge_block else ""
    )
    criteria_block = (
        "【验收标准（逐条核对）】\n"
        + "\n".join(f"- {item}" for item in acceptance_criteria)
        + "\n"
        if acceptance_criteria
        else ""
    )
    system = _project_review_system(
        "\n- ".join(_PROJECT_REVIEW_VIEW_RULES.values()),
        language,
        knowledge_section,
        criteria_block,
    )
    user = (
        f"需求：\n{requirement}\n\n"
        f"项目语言：{language}\n\n"
        f"项目文件（行号仅用于定位，不属于文件内容）：\n{_files_block(files)}\n\n"
        "请输出包含 items 与 summary 的 JSON。"
    )
    return system, user


def review_project_view_prompt(
    view: str,
    files: list[ProjectFile],
    requirement: str,
    language: str,
    knowledge_hits: list[RagHit] | None = None,
    acceptance_criteria: list[str] | None = None,
) -> tuple[str, str]:
    """多文件项目单视角审查提示词。"""
    if view not in _PROJECT_REVIEW_VIEW_RULES:
        raise ValueError(f"不支持的审核视角：{view}")
    knowledge_block = _knowledge_block(knowledge_hits)
    knowledge_section = (
        f"审核依据（知识库条款）：\n{knowledge_block}\n" if knowledge_block else ""
    )
    criteria_block = (
        "【验收标准（逐条核对）】\n"
        + "\n".join(f"- {item}" for item in acceptance_criteria)
        + "\n"
        if acceptance_criteria
        else ""
    )
    system = _project_review_system(
        f"本次只审核 {view} 视角，不要输出其他视角的问题。{_PROJECT_REVIEW_VIEW_RULES[view]}",
        language,
        knowledge_section,
        criteria_block,
    )
    user = (
        f"需求：\n{requirement}\n\n"
        f"项目语言：{language}\n\n"
        f"项目文件：\n{_files_block(files)}\n\n"
        f"本次只输出 {view} 视角的问题，仍使用 items 与 summary 两个字段。"
    )
    return system, user


def fix_project_prompt(
    files: list[ProjectFile],
    issue_lines: list[str],
    confirmed: ConfirmedRequirement,
) -> tuple[str, str]:
    """多文件项目定向修复提示词。"""
    system = (
        "你是负责多文件项目缺陷修复的工程师，只输出一个 JSON 对象。规则：\n"
        "1. 只修复列出的问题及其根因，禁止顺手重构无关文件；\n"
        "2. 保持原有文件路径、公开接口、入口文件和运行命令不变；\n"
        "3. 可以新增必要的测试或资源文件，但不能删除现有文件；\n"
        "4. 输出 files 数组，每项包含 path、role、content，content 必须是完整文件；\n"
        "5. 修复后项目必须仍可按 run_command 运行；\n"
        "6. 禁止通过删除断言、吞异常、写死结果来让检查通过。\n\n"
        "请输出与生成阶段相同的 files 结构。"
    )
    user = (
        f"需求：\n{_pretty(confirmed.model_dump())}\n\n"
        f"当前项目文件：\n{_files_block(files, numbered=False)}\n\n"
        "待修复问题（file_path/line/view）：\n"
        + "\n".join(issue_lines)
        + "\n\n请输出包含 project_name、language、entry_file、run_command、files 的 JSON。"
    )
    return system, user


# ===========================================================================
# 环节 6：项目分步生成（先计划，再逐文件输出纯文本）
# ===========================================================================
def plan_project_prompt(
    confirmed: ConfirmedRequirement, knowledge_hits: list[RagHit] | None = None
) -> tuple[str, str]:
    """第一阶段：只输出文件计划，不输出文件内容，避免长 JSON 被截断。"""
    knowledge_block = _knowledge_block(knowledge_hits)
    knowledge_rule = f"\n规范条款：\n{knowledge_block}\n" if knowledge_block else ""
    system = (
        "你是资深项目架构师，只输出一个 JSON 对象，用于规划一个小型可运行项目。\n"
        "字段：project_name、language、entry_file、run_command、files。\n"
        "files 每项只包含 path、role、purpose，不包含 content。\n"
        "规划规则：\n"
        "1. 4~12 个文件，按职责拆分，禁止空文件；\n"
        "2. 必须有入口文件和 README.md；HTML 必须有 index.html、styles.css、app.js；\n"
        "3. Java 用纯 JDK，package 与目录一致；C 用 C11，源文件/头文件分离；\n"
        "4. Python 仅标准库，测试放 tests/test_*.py；\n"
        "5. run_command 必须能直接在本机执行；\n"
        "6. file 的 path 用项目内相对路径，禁止绝对路径与 ../。" + knowledge_rule
    )
    user = (
        f"需求契约：\n{_pretty(confirmed.model_dump())}\n\n"
        "请输出文件计划 JSON；不要输出任何文件内容。"
    )
    return system, user


def generate_project_file_prompt(
    confirmed: ConfirmedRequirement,
    plan: dict[str, Any],
    target: dict[str, Any],
    generated_files: list[ProjectFile],
) -> tuple[str, str]:
    """第二阶段：只生成一个文件的纯文本内容，避免 JSON 字符串转义问题。"""
    language = LANGUAGE_LABELS.get(confirmed.language, confirmed.language)
    existing = _files_block(generated_files, numbered=False) if generated_files else "（暂无）"
    system = (
        f"你是资深 {language} 工程师。本次只输出一个文件的完整内容，"
        "不要输出解释、不要输出 markdown 围栏、不要输出 diff 或省略号。\n"
        "要求：\n"
        "1. 内容必须完整、可直接写入文件并参与构建；\n"
        "2. 与项目计划、入口文件、已生成文件中的类名/函数名/路径引用保持一致；\n"
        "3. 不引入网络、数据库、密钥或第三方依赖；\n"
        "4. 对 HTML/CSS/JS 使用原生实现；对 Java/C/Python 只用标准库；\n"
        "5. 代码中的中文使用 UTF-8，不要写 TODO/占位内容。"
    )
    user = (
        f"需求契约：\n{_pretty(confirmed.model_dump())}\n\n"
        f"项目计划：\n{_pretty(plan)}\n\n"
        f"本次要生成的文件：\n{_pretty(target)}\n\n"
        f"已生成文件（用于保持接口一致，不要重复输出它们）：\n{existing}\n\n"
        f"请直接输出 {target.get('path')} 的完整文件内容。"
    )
    return system, user
