"""意图识别兜底分类器：不依赖大模型也能分辨聊天、代码生成与代码审核。

使用场景：
1. 离线模式（FORCE_MOCK 或显式 LLM_PROVIDER=mock）下的“智能对话”模式；
2. 大模型意图识别调用失败或返回非法值时的回退方案。

规则只做“保守判断”：只有明确出现“写/实现/生成……”等动作，或输入本身
已经是代码时，才分流到代码链路；其余都按普通聊天处理，避免误触发耗时流程。
"""

from __future__ import annotations

import re

# 代码特征行：常见语言的定义、导入、控制流、打印/返回语句
_CODE_LINE_RE = re.compile(
    r"^\s*(def\s+\w+\s*\(|class\s+\w+\s*[\(:]|import\s+\w+|from\s+\w+\s+import\s+|"
    r"function\s+\w+\s*\(|#include\s*[<\"]|public\s+|private\s+|print\s*\(|"
    r"return\b|for\s+.+\s+in\s+.+:|while\s+.+:|if\s+.+:|elif\s+.+:|else\s*:|"
    r"const\s+\w+|let\s+\w+|var\s+\w+|console\.log\s*\()",
    re.MULTILINE,
)

# 代码块围栏（```python 等）
_CODE_FENCE_RE = re.compile(r"```[\w+-]*\s*\n")

# 代码审核意图关键词（只放明确的审核动作，避免“这段代码”误伤“解释这段代码”）
_REVIEW_RE = re.compile(
    r"审核|审查|评审|review|找\s*bug|找错|找问题|有什么问题|哪里有问题|哪有问题|"
    r"问题在哪|检查一下|检查这段|检查代码|代码检查|优化|重构|代码规范|"
    r"漏洞|安全隐患|安全吗|看看.*(代码|函数)|看一下.*(代码|函数)|帮我看看",
    re.IGNORECASE,
)

# 明确的代码生成请求句式（“写一个/用某语言做/实现……”等）
_STRONG_GENERATE_RE = re.compile(
    r"实现|开发|制作|编写|创建|搭建|补全|生成代码|生成一个|生成一段|生成个|"
    r"写一个|写一段|写个|帮我写|帮忙写|请写|做一个|做个|代码实现|"
    r"用\s*\S{1,16}?\s*(做|写|实现|开发|制作|编写)",
    re.IGNORECASE,
)

# 较弱动词：只有同时出现代码类名词时才判为代码生成，避免“写一首诗”被误判
_WEAK_GENERATE_RE = re.compile(r"写|生成|设计|完成|改", re.IGNORECASE)
_CODE_OBJECT_RE = re.compile(
    r"函数|代码|程序|脚本|网页|页面|网站|项目|算法|类|接口|组件|游戏|"
    r"管理系统|计算器|工具|模块|爬虫|demo|案例|方法",
    re.IGNORECASE,
)

# 只是要求解释现有代码（更接近知识问答，走普通聊天）
_EXPLAIN_RE = re.compile(r"解释|什么意思|怎么理解|讲解|看不懂|含义|作用是什么")


def looks_like_code(text: str) -> bool:
    """判断文本中是否包含代码块或明显的代码语句。"""
    if _CODE_FENCE_RE.search(text) or "```" in text:
        return True
    return bool(_CODE_LINE_RE.search(text))


def classify_intent_rules(text: str) -> str:
    """规则版意图分类，返回 chat / generate / review。

    判定顺序：
    1. 输入里有代码：
       - 出现审核关键词 → review；
       - 要求生成且不是“解释代码”→ generate；
       - 要求解释 → chat；
       - 只是贴出代码 → review。
    2. 输入里没有代码：
       - 明确要求写代码/项目 → generate；
       - 其余（问候、知识问答、闲聊等）→ chat。
    """
    content = (text or "").strip()
    if not content:
        return "chat"

    has_code = looks_like_code(content)
    wants_review = bool(_REVIEW_RE.search(content))
    wants_generate = bool(
        _STRONG_GENERATE_RE.search(content)
        or (_WEAK_GENERATE_RE.search(content) and _CODE_OBJECT_RE.search(content))
    )
    wants_explain = bool(_EXPLAIN_RE.search(content))

    if has_code:
        if wants_review:
            return "review"
        if wants_generate and not wants_explain:
            return "generate"
        if wants_explain:
            return "chat"
        return "review"
    if wants_generate:
        return "generate"
    return "chat"
