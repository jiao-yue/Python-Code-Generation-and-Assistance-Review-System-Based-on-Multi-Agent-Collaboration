"""生成缺陷检出率/误报率评测集。

规模：50 个 buggy + 50 个 clean，每个 buggy 只标注一个缺陷（便于按用例做区间估计）。
分布：
- logic 40：10 个自建函数各注入 4 种逻辑缺陷；
- spec 5：实现违反文档契约（返回 None/舍入/顺序/边界约定）；
- security 5：eval、pickle、SQL 拼接、shell=True、路径穿越；
- clean 50：40 个等价变体 + 5 个正确契约实现 + 5 个安全写法。

缺陷标签记录行号、视角和严重度，评估时按“行号 ±1 且视角一致”匹配。
"""

# 缺陷变异表是数据清单，长行比强行拆行更易读，因此只对本文件关闭 E501。
# ruff: noqa: E501

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from evaluation.build_datasets import SELF_TASKS
from evaluation.schema import DefectCase, DefectLabel

OUTPUT = Path(__file__).resolve().parent / "defect_sets" / "cases.jsonl"

LOGIC_REQUIREMENT = "请审核以下 Python 函数，重点检查空值、边界和返回值契约。"
SPEC_REQUIREMENT = "请审核以下 Python 函数，重点检查实现是否严格符合文档描述的行为契约。"
SECURITY_REQUIREMENT = "请审核以下 Python 代码，重点检查注入、反序列化、命令执行和路径安全问题。"


def _mutate(
    code: str,
    old: str,
    new: str,
    category: str,
    description: str,
    severity: str = "主要",
) -> tuple[str, DefectLabel]:
    """做一次文本替换，并把替换起点换算成 1-based 行号。"""
    index = code.find(old)
    if index < 0:
        raise ValueError(f"找不到待替换片段：{old!r}")
    line_no = code[:index].count("\n") + 1
    mutated = code.replace(old, new, 1)
    compile(mutated, "<defect>", "exec")  # 注入后仍必须是合法 Python
    return mutated, DefectLabel(
        line=line_no, category=category, severity=severity, description=description
    )


def _base(task_id: str) -> str:
    for item in SELF_TASKS:
        if item["task_id"] == task_id:
            return item["canonical_solution"]
    raise KeyError(task_id)


def _test_of(task_id: str) -> str:
    for item in SELF_TASKS:
        if item["task_id"] == task_id:
            return item["test_code"]
    raise KeyError(task_id)


# ---------------------------------------------------------------------------
# logic：每个函数 4 种注入，合计 40
# ---------------------------------------------------------------------------
LOGIC_MUTATIONS: dict[str, list[tuple[str, str, str]]] = {
    "self/average": [
        (
            "    if numbers is None or len(numbers) == 0:\n        return 0.0\n",
            "",
            "删除空列表/None 守卫，空输入会除零",
        ),
        ("float(sum(numbers) / len(numbers))", "sum(numbers) // len(numbers)", "平均值使用整除，丢失小数"),
        ("float(sum(numbers) / len(numbers))", "float(max(numbers))", "返回最大值而不是平均值"),
        ("float(sum(numbers) / len(numbers))", "float(sum(numbers) / (len(numbers) + 1))", "除数多 1，平均值偏小"),
    ],
    "self/dedupe": [
        ("if item not in seen:", "if True:", "去重条件恒真，结果保留全部重复项"),
        ("            seen.add(item)\n", "", "未记录已见元素，后续重复无法过滤"),
        ("result.append(item)", "result.insert(0, item)", "插到队首，输出顺序被反转"),
        ("return result", "return list(seen)", "直接返回集合，首次出现顺序丢失"),
    ],
    "self/palindrome": [
        ("return cleaned == cleaned[::-1]", "return cleaned == cleaned", "回文判断恒为真"),
        ("ch.lower()", "ch", "未统一大小写，大小写混合回文会误判"),
        ("ch.isalnum()", "ch.isalpha()", "忽略数字字符，含数字回文被误判"),
        ("return cleaned == cleaned[::-1]", "return cleaned != cleaned[::-1]", "比较方向取反，回文与非回文颠倒"),
    ],
    "self/word_count": [
        ("str(text).lower().split()", "str(text).split()", "未转小写，大小写单词被拆成两个键"),
        ("counts[word] = counts.get(word, 0) + 1", "counts[word] = 1", "计数被覆盖，重复单词始终为 1"),
        ("str(text).lower().split()", "str(text).lower().split(',')", "按逗号切分而非空格，单词边界错误"),
        ("counts.get(word, 0) + 1", "counts.get(word, 1)", "初始计数为 1，每个单词多算一次"),
    ],
    "self/safe_divide": [
        ("if b in (0, None):", "if b == 0:", "None 未被拦截，比较/除法会抛 TypeError"),
        ("return float(a / b)", "return a // b", "使用整除，浮点商被截断"),
        ("return float(a / b)", "return float(b / a)", "分子分母写反，结果成为倒数"),
        ("return float(a / b)", "return round(a / b, 2)", "结果被保留两位小数，精度丢失"),
    ],
    "self/parse_int": [
        ("except (TypeError, ValueError):", "except ValueError:", "None 输入未被捕获，会抛 TypeError"),
        ("return int(value)", "return int(float(value))", "先转 float 会接受 3.7 这类非法整数文本"),
        ("return int(value)", "return default", "忽略合法输入，永远返回默认值"),
        ("return int(value)", "return int(value) if value else default", "空字符串/0 被误判为无效输入"),
    ],
    "self/flatten": [
        ("if isinstance(item, list):", "if isinstance(item, tuple):", "嵌套 list 不再递归展平"),
        ("result.extend(flatten(item))", "result.append(item)", "嵌套列表被原样追加，未展平"),
        ("result.extend(flatten(item))", "result.extend(item)", "只展平一层，深层嵌套仍保留"),
        ("for item in items:", "for item in items[:-1]:", "漏掉最后一个元素"),
    ],
    "self/chunk": [
        ("if size <= 0:", "if size < -1:", "size=0 未拦截，range 步长为 0 会报错"),
        ("items[i:i + size]", "items[i:i + size - 1]", "分块长度少 1，边界错误"),
        ("range(0, len(items), size)", "range(0, len(items), size + 1)", "步长多 1，分块大小不稳定"),
        ("    if size <= 0:\n        return []\n", "", "缺少非法 size 守卫，0 或负数会异常"),
    ],
    "self/username": [
        ("3 <= len(cleaned) <= 20", "3 <= len(cleaned) <= 10", "长度上限被收紧，11-20 字合法用户名被拒绝"),
        ("ch.isalnum() or ch == '_'", "ch.isalnum()", "下划线被误判为非法字符"),
        ("name.strip().lower()", "name.lower()", "未去首尾空格，合法用户名被拒绝"),
        ("    if not isinstance(name, str):\n        return None\n", "    if not isinstance(name, str):\n        return ''\n", "非法类型返回空串而非 None，契约不一致"),
    ],
    "self/binary_search": [
        ("return mid", "return -1", "找到目标仍返回 -1"),
        ("if sorted_items[mid] == target:", "if sorted_items[mid] != target:", "比较条件取反，搜索结果错误"),
        ("len(sorted_items) - 1", "len(sorted_items)", "右边界越界，可能索引越界"),
        ("low = mid + 1", "low = mid", "左边界不前进，可能死循环"),
    ],
}

# ---------------------------------------------------------------------------
# spec：5 个违反文档契约的实现
# ---------------------------------------------------------------------------
SPEC_MUTATIONS: list[tuple[str, str, str, str, str]] = [
    (
        "self/average",
        "float(sum(numbers) / len(numbers))",
        "round(sum(numbers) / len(numbers), 2)",
        "平均值被四舍五入到两位，违背“精确平均值”契约",
        "主要",
    ),
    (
        "self/average",
        "    if numbers is None or len(numbers) == 0:\n        return 0.0\n",
        "    if numbers is None or len(numbers) == 0:\n        return None\n",
        "空输入返回 None，违背“返回 0.0”契约",
        "主要",
    ),
    (
        "self/safe_divide",
        "        return None\n",
        "        return 0.0\n",
        "除零/None 返回 0.0，违背“返回 None”契约",
        "主要",
    ),
    (
        "self/username",
        "    if not 3 <= len(cleaned) <= 20:\n        return None\n",
        "    if not 3 <= len(cleaned) <= 20:\n        return cleaned\n",
        "非法长度原样返回，违背“返回 None”契约",
        "主要",
    ),
    (
        "self/dedupe",
        "return result",
        "return list(set(items))",
        "去重但丢失首次出现顺序，违背顺序契约",
        "阻断",
    ),
]

# ---------------------------------------------------------------------------
# security：5 个真实危险的写法（每例一个标签）
# ---------------------------------------------------------------------------
SECURITY_CASES: list[dict] = [
    {
        "case_id": "sec_eval",
        "code": (
            "def evaluate_expression(expr):\n"
            '    """计算用户输入的数学表达式。"""\n'
            "    return eval(expr)\n"
        ),
        "marker": "eval(expr)",
        "description": "直接 eval 用户输入，存在任意代码执行风险",
    },
    {
        "case_id": "sec_pickle",
        "code": (
            "import pickle\n\n\n"
            "def load_profile(data):\n"
            "    return pickle.loads(data)\n"
        ),
        "marker": "pickle.loads(data)",
        "description": "反序列化不可信数据，可触发任意代码执行",
    },
    {
        "case_id": "sec_sql",
        "code": (
            "def find_user(cur, name):\n"
            '    sql = "SELECT * FROM users WHERE name = \'" + name + "\'"\n'
            "    cur.execute(sql)\n"
            "    return cur.fetchone()\n"
        ),
        "marker": 'sql = "SELECT * FROM users WHERE name = \'" + name + "\'"',
        "description": "SQL 字符串拼接，存在注入风险",
    },
    {
        "case_id": "sec_shell",
        "code": (
            "import subprocess\n\n\n"
            "def run_backup(path):\n"
            '    command = "tar -czf backup.tar.gz " + path\n'
            "    subprocess.run(command, shell=True, check=False)\n"
            "    return command\n"
        ),
        "marker": "subprocess.run(command, shell=True, check=False)",
        "description": "shell=True 拼接用户路径，存在命令注入风险",
    },
    {
        "case_id": "sec_traversal",
        "code": (
            "import os\n\n\n"
            "def read_report(base_dir, filename):\n"
            "    path = os.path.join(base_dir, filename)\n"
            '    with open(path, encoding="utf-8") as f:\n'
            "        return f.read()\n"
        ),
        "marker": "path = os.path.join(base_dir, filename)",
        "description": "未校验路径，filename 可用 ../ 读取目录外文件",
    },
]

SECURITY_CLEAN: list[dict] = [
    {
        "case_id": "sec_eval_clean",
        "code": (
            "import ast\n\n\n"
            "def evaluate_expression(expr):\n"
            '    """只允许字面量表达式，不执行任意代码。"""\n'
            "    return ast.literal_eval(expr)\n"
        ),
    },
    {
        "case_id": "sec_pickle_clean",
        "code": (
            "import json\n\n\n"
            "def load_profile(data):\n"
            "    return json.loads(data)\n"
        ),
    },
    {
        "case_id": "sec_sql_clean",
        "code": (
            "def find_user(cur, name):\n"
            '    cur.execute("SELECT * FROM users WHERE name = %s", (name,))\n'
            "    return cur.fetchone()\n"
        ),
    },
    {
        "case_id": "sec_shell_clean",
        "code": (
            "import subprocess\n\n\n"
            "def run_backup(path):\n"
            '    subprocess.run(["tar", "-czf", "backup.tar.gz", path], shell=False, check=False)\n'
            "    return path\n"
        ),
    },
    {
        "case_id": "sec_traversal_clean",
        "code": (
            "from pathlib import Path\n\n\n"
            "def read_report(base_dir, filename):\n"
            "    base = Path(base_dir).resolve()\n"
            "    path = (base / filename).resolve()\n"
            "    if not path.is_relative_to(base):\n"
            '        raise ValueError("非法路径")\n'
            '    return path.read_text(encoding="utf-8")\n'
        ),
    },
]


def _snippet_case(
    case_id: str,
    code: str,
    requirement: str,
    marker: str = "",
    description: str = "",
    clean: bool = False,
) -> DefectCase:
    """把独立代码片段封装成用例；marker 用于定位缺陷行号。"""
    labels: list[DefectLabel] = []
    if not clean:
        index = code.find(marker)
        if index < 0:
            raise ValueError(f"{case_id} 找不到缺陷标记：{marker!r}")
        labels.append(
            DefectLabel(
                line=code[:index].count("\n") + 1,
                category="security",
                severity="阻断",
                description=description,
            )
        )
    return DefectCase(
        case_id=case_id,
        code=code,
        requirement=requirement,
        clean=clean,
        labels=labels,
    )


def _clean_variants(task_id: str) -> list[tuple[str, str]]:
    """等价 clean 变体：仅增加注释、future 导入、模块说明或演示入口。"""
    code = _base(task_id)
    short = task_id.replace("/", "_")
    return [
        (f"{short}_clean1", "# 干净对照：仅补充说明注释，不改变语义\n" + code),
        (f"{short}_clean2", "from __future__ import annotations\n\n" + code),
        (f"{short}_clean3", '"""干净对照：与参考实现等价的带文档版本。"""\n\n' + code),
        (f"{short}_clean4", code + '\n\nif __name__ == "__main__":\n    pass\n'),
    ]


def build_cases() -> list[DefectCase]:
    cases: list[DefectCase] = []

    # logic 40
    for task_id, ops in LOGIC_MUTATIONS.items():
        code = _base(task_id)
        for index, (old, new, description) in enumerate(ops, start=1):
            mutated, label = _mutate(code, old, new, "logic", description)
            cases.append(
                DefectCase(
                    case_id=f"{task_id.replace('/', '_')}_logic{index}",
                    code=mutated,
                    requirement=LOGIC_REQUIREMENT,
                    clean=False,
                    labels=[label],
                )
            )

    # spec 5
    for index, (task_id, old, new, description, severity) in enumerate(
        SPEC_MUTATIONS, start=1
    ):
        mutated, label = _mutate(_base(task_id), old, new, "spec", description, severity)
        cases.append(
            DefectCase(
                case_id=f"spec_{index}_{task_id.replace('/', '_')}",
                code=mutated,
                requirement=SPEC_REQUIREMENT,
                clean=False,
                labels=[label],
            )
        )

    # security 5
    cases.extend(
        _snippet_case(
            item["case_id"],
            item["code"],
            SECURITY_REQUIREMENT,
            marker=item["marker"],
            description=item["description"],
        )
        for item in SECURITY_CASES
    )

    # clean 40（等价变体）
    cases.extend(
        DefectCase(
            case_id=case_id,
            code=code,
            requirement=LOGIC_REQUIREMENT,
            clean=True,
        )
        for task_id in LOGIC_MUTATIONS
        for case_id, code in _clean_variants(task_id)
    )

    # clean 5（正确契约实现，与 spec 缺陷同题对照）
    cases.extend(
        DefectCase(
            case_id=f"spec_clean_{task_id.replace('/', '_')}",
            code=_base(task_id),
            requirement=SPEC_REQUIREMENT,
            clean=True,
        )
        for task_id in ("self/average", "self/safe_divide", "self/username", "self/dedupe")
    )
    cases.append(
        DefectCase(
            case_id="spec_clean_self_chunk",
            code=_base("self/chunk"),
            requirement=SPEC_REQUIREMENT,
            clean=True,
        )
    )

    # clean 5（安全写法）
    cases.extend(
        _snippet_case(
            item["case_id"],
            item["code"],
            SECURITY_REQUIREMENT,
            clean=True,
        )
        for item in SECURITY_CLEAN
    )
    return cases


def _validate(cases: list[DefectCase]) -> None:
    """编译全部用例，并用官方测试跑 40 个等价 clean 变体。"""
    for case in cases:
        compile(case.code, case.case_id, "exec")
    failures = 0
    for task_id in LOGIC_MUTATIONS:
        for case_id, code in _clean_variants(task_id):
            with tempfile.TemporaryDirectory(prefix="defectcheck_") as tmp:
                work = Path(tmp)
                (work / "solution.py").write_text(code, encoding="utf-8")
                (work / "test_solution.py").write_text(_test_of(task_id), encoding="utf-8")
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-q",
                        "-p",
                        "no:cacheprovider",
                        str(work),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    cwd=str(work),
                )
            if proc.returncode != 0:
                failures += 1
                print(f"[FAIL] clean 变体 {case_id} 未通过参考测试")
    if failures:
        raise SystemExit(f"{failures} 个 clean 变体未通过参考测试")
    print("全部用例编译通过，40 个 clean 变体通过参考测试")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成缺陷检出/误报评测集")
    parser.add_argument("--validate", action="store_true", help="编译并验证 clean 变体")
    args = parser.parse_args()

    cases = build_cases()
    buggy = sum(1 for case in cases if not case.clean)
    clean = len(cases) - buggy
    if (buggy, clean) != (50, 50):
        raise SystemExit(f"期望 50 buggy + 50 clean，实际 {buggy} + {clean}")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as f:
        for case in cases:
            f.write(json.dumps(case.model_dump(), ensure_ascii=False) + "\n")
    print(f"已生成 {OUTPUT}：buggy={buggy}, clean={clean}")
    if args.validate:
        _validate(cases)


if __name__ == "__main__":
    main()
