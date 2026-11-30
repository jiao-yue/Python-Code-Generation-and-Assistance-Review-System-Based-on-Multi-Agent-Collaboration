"""从官方数据构建固定评测子集。

用法：
    python -m evaluation.build_datasets
    python -m evaluation.build_datasets --validate
    python -m evaluation.build_datasets --humaneval 50 --mbpp 50 --validate

脚本只读取 evaluation/datasets/raw 下的官方文件，输出：
    humaneval.jsonl / mbpp.jsonl / self10.jsonl
默认取官方前 50 题（HumanEval 共 164 题、MBPP 共 974 题），
任务顺序固定、可复现，不依赖运行时下载。
"""

from __future__ import annotations

import argparse
import ast
import gzip
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from evaluation.schema import EvaluationTask

DATASET_DIR = Path(__file__).resolve().parent / "datasets"
RAW_DIR = DATASET_DIR / "raw"

# 默认评测规模：HumanEval 50 题 + MBPP 50 题 + 自建 10 题 = 110 题。
# 扩样只影响抽样数量，不改变题序，因此不同批次之间仍可逐题对齐。
DEFAULT_HUMANEVAL = 50
DEFAULT_MBPP = 50
RAW_SOURCES = {
    "HumanEval.jsonl.gz": (
        "https://raw.githubusercontent.com/openai/human-eval/master/data/HumanEval.jsonl.gz"
    ),
    "mbpp.jsonl": (
        "https://raw.githubusercontent.com/google-research/google-research/master/mbpp/mbpp.jsonl"
    ),
}


# ---------------------------------------------------------------------------
# 自建任务：覆盖空值、边界、字符串、搜索、结构化数据等常见场景
# ---------------------------------------------------------------------------
SELF_TASKS: list[dict] = [
    {
        "task_id": "self/average",
        "entry_point": "average",
        "prompt": "实现 average(numbers)，计算数字列表平均值；空列表或 None 返回 0.0。",
        "canonical_solution": (
            "def average(numbers):\n"
            "    if numbers is None or len(numbers) == 0:\n"
            "        return 0.0\n"
            "    return float(sum(numbers) / len(numbers))\n"
        ),
        "test_code": (
            "from solution import average\n\n"
            "def test_empty():\n    assert average([]) == 0.0\n\n"
            "def test_none():\n    assert average(None) == 0.0\n\n"
            "def test_normal():\n    assert average([1, 2, 3]) == 2.0\n"
        ),
    },
    {
        "task_id": "self/dedupe",
        "entry_point": "dedupe_preserve_order",
        "prompt": "实现 dedupe_preserve_order(items)，去重并保持首次出现顺序。",
        "canonical_solution": (
            "def dedupe_preserve_order(items):\n"
            "    seen = set()\n"
            "    result = []\n"
            "    for item in items:\n"
            "        if item not in seen:\n"
            "            seen.add(item)\n"
            "            result.append(item)\n"
            "    return result\n"
        ),
        "test_code": (
            "from solution import dedupe_preserve_order\n\n"
            "def test_order():\n    assert dedupe_preserve_order([3, 1, 3, 2, 1]) == [3, 1, 2]\n\n"
            "def test_empty():\n    assert dedupe_preserve_order([]) == []\n"
        ),
    },
    {
        "task_id": "self/palindrome",
        "entry_point": "is_palindrome",
        "prompt": "实现 is_palindrome(text)，忽略大小写和非字母数字字符。",
        "canonical_solution": (
            "def is_palindrome(text):\n"
            "    if not isinstance(text, str):\n"
            "        return False\n"
            "    cleaned = ''.join(ch.lower() for ch in text if ch.isalnum())\n"
            "    return cleaned == cleaned[::-1]\n"
        ),
        "test_code": (
            "from solution import is_palindrome\n\n"
            "def test_true():\n    assert is_palindrome('A man, a plan, a canal: Panama')\n\n"
            "def test_false():\n    assert not is_palindrome('abc')\n\n"
            "def test_non_string():\n    assert not is_palindrome(None)\n"
        ),
    },
    {
        "task_id": "self/word_count",
        "entry_point": "word_count",
        "prompt": "实现 word_count(text)，返回每个单词出现次数（小写、按空格切分）。",
        "canonical_solution": (
            "def word_count(text):\n"
            "    counts = {}\n"
            "    for word in str(text).lower().split():\n"
            "        counts[word] = counts.get(word, 0) + 1\n"
            "    return counts\n"
        ),
        "test_code": (
            "from solution import word_count\n\n"
            "def test_count():\n    assert word_count('A a b') == {'a': 2, 'b': 1}\n\n"
            "def test_empty():\n    assert word_count('') == {}\n"
        ),
    },
    {
        "task_id": "self/safe_divide",
        "entry_point": "safe_divide",
        "prompt": "实现 safe_divide(a, b)，b 为 0 或 None 时返回 None，否则返回浮点商。",
        "canonical_solution": (
            "def safe_divide(a, b):\n"
            "    if b in (0, None):\n"
            "        return None\n"
            "    return float(a / b)\n"
        ),
        "test_code": (
            "from solution import safe_divide\n\n"
            "def test_zero():\n    assert safe_divide(1, 0) is None\n\n"
            "def test_none():\n    assert safe_divide(1, None) is None\n\n"
            "def test_normal():\n    assert safe_divide(6, 3) == 2.0\n"
        ),
    },
    {
        "task_id": "self/parse_int",
        "entry_point": "parse_int",
        "prompt": "实现 parse_int(value, default=0)，无法转成整数时返回 default。",
        "canonical_solution": (
            "def parse_int(value, default=0):\n"
            "    try:\n"
            "        return int(value)\n"
            "    except (TypeError, ValueError):\n"
            "        return default\n"
        ),
        "test_code": (
            "from solution import parse_int\n\n"
            "def test_int():\n    assert parse_int('42') == 42\n\n"
            "def test_bad():\n    assert parse_int('x', -1) == -1\n\n"
            "def test_none():\n    assert parse_int(None) == 0\n"
        ),
    },
    {
        "task_id": "self/flatten",
        "entry_point": "flatten",
        "prompt": "实现 flatten(items)，把任意深度的嵌套列表展平为一维列表。",
        "canonical_solution": (
            "def flatten(items):\n"
            "    result = []\n"
            "    for item in items:\n"
            "        if isinstance(item, list):\n"
            "            result.extend(flatten(item))\n"
            "        else:\n"
            "            result.append(item)\n"
            "    return result\n"
        ),
        "test_code": (
            "from solution import flatten\n\n"
            "def test_nested():\n    assert flatten([1, [2, [3]], 4]) == [1, 2, 3, 4]\n\n"
            "def test_empty():\n    assert flatten([]) == []\n"
        ),
    },
    {
        "task_id": "self/chunk",
        "entry_point": "chunk",
        "prompt": "实现 chunk(items, size)，按 size 切分列表；size <= 0 返回空列表。",
        "canonical_solution": (
            "def chunk(items, size):\n"
            "    if size <= 0:\n"
            "        return []\n"
            "    return [items[i:i + size] for i in range(0, len(items), size)]\n"
        ),
        "test_code": (
            "from solution import chunk\n\n"
            "def test_chunk():\n    assert chunk([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]\n\n"
            "def test_bad_size():\n    assert chunk([1, 2], 0) == []\n"
        ),
    },
    {
        "task_id": "self/username",
        "entry_point": "normalize_username",
        "prompt": (
            "实现 normalize_username(name)：去首尾空格、转小写；只允许字母数字和下划线，"
            "长度 3-20，否则返回 None。"
        ),
        "canonical_solution": (
            "def normalize_username(name):\n"
            "    if not isinstance(name, str):\n"
            "        return None\n"
            "    cleaned = name.strip().lower()\n"
            "    if not 3 <= len(cleaned) <= 20:\n"
            "        return None\n"
            "    if not all(ch.isalnum() or ch == '_' for ch in cleaned):\n"
            "        return None\n"
            "    return cleaned\n"
        ),
        "test_code": (
            "from solution import normalize_username\n\n"
            "def test_normal():\n    assert normalize_username('  Alice_01 ') == 'alice_01'\n\n"
            "def test_short():\n    assert normalize_username('ab') is None\n\n"
            "def test_space():\n    assert normalize_username('a b') is None\n"
        ),
    },
    {
        "task_id": "self/binary_search",
        "entry_point": "binary_search",
        "prompt": "实现 binary_search(sorted_items, target)，返回下标；不存在返回 -1。",
        "canonical_solution": (
            "def binary_search(sorted_items, target):\n"
            "    low, high = 0, len(sorted_items) - 1\n"
            "    while low <= high:\n"
            "        mid = (low + high) // 2\n"
            "        if sorted_items[mid] == target:\n"
            "            return mid\n"
            "        if sorted_items[mid] < target:\n"
            "            low = mid + 1\n"
            "        else:\n"
            "            high = mid - 1\n"
            "    return -1\n"
        ),
        "test_code": (
            "from solution import binary_search\n\n"
            "def test_found():\n    assert binary_search([1, 3, 5, 7], 5) == 2\n\n"
            "def test_missing():\n    assert binary_search([1, 3, 5, 7], 2) == -1\n\n"
            "def test_empty():\n    assert binary_search([], 1) == -1\n"
        ),
    },
]


# ---------------------------------------------------------------------------
# 官方数据转换
# ---------------------------------------------------------------------------
def _load_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _load_humaneval() -> list[dict]:
    with gzip.open(RAW_DIR / "HumanEval.jsonl.gz", "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _infer_entry_point(code: str) -> str | None:
    """MBPP 没有 entry_point 字段，从代码里取唯一的顶层函数名。"""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    names = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
    return names[0] if len(names) == 1 else None


def _build_humaneval(limit: int = DEFAULT_HUMANEVAL) -> list[EvaluationTask]:
    tasks: list[EvaluationTask] = []
    for raw in _load_humaneval()[:limit]:
        task_id = str(raw["task_id"]).replace("/", "_").lower()
        entry = raw["entry_point"]
        # HumanEval 的 prompt 含有 import 和函数签名，官方评测会把 prompt 与
        # canonical_solution 拼起来执行；这里也同样拼成完整参考实现。
        full_solution = raw["prompt"] + raw["canonical_solution"]
        # 官方测试有两种写法：多数通过 check(candidate) 调候选函数，少数直接引用
        # 函数名；个别题目（如 find_zero/decode_cyclic）还依赖 prompt 里的辅助函数。
        # 因此导入整个 solution 模块，把顶层符号注入测试模块，再显式绑定候选函数。
        test_code = (
            "import solution as _solution\n\n"
            "for _name in dir(_solution):\n"
            "    if not _name.startswith('_') and not _name.startswith('test'):\n"
            "        globals().setdefault(_name, getattr(_solution, _name))\n\n"
            f"_candidate = _solution.{entry}\n\n"
            f"{raw['test']}\n\n"
            f"def test_{task_id}():\n"
            f"    check(_candidate)\n"
        )
        tasks.append(
            EvaluationTask(
                task_id=f"humaneval/{raw['task_id'].split('/')[-1]}",
                source="humaneval",
                prompt=raw["prompt"],
                entry_point=entry,
                test_code=test_code,
                canonical_solution=full_solution,
                category="general",
                metadata={"license": "MIT", "origin": "openai/human-eval"},
            )
        )
    return tasks


def _build_mbpp(limit: int = DEFAULT_MBPP) -> list[EvaluationTask]:
    tasks: list[EvaluationTask] = []
    for raw in _load_jsonl(RAW_DIR / "mbpp.jsonl"):
        if len(tasks) >= limit:
            break
        code = raw.get("code") or ""
        tests = raw.get("test_list") or []
        setup = raw.get("test_setup_code") or ""
        entry = _infer_entry_point(code)
        # 只选单一顶层函数、无额外 setup、测试非空的任务，便于直接隔离执行。
        if not entry or not tests or setup:
            continue
        body = "\n".join(f"    {line}" for line in tests)
        # MBPP 官方代码里存在 test_ 开头的函数名（如 test_distinct）。直接 from 导入
        # 会被 pytest 当作测试函数收集并索要 fixture，因此统一改名后再断言。
        body = re.sub(rf"\b{re.escape(entry)}\b", "_candidate", body)
        test_code = (
            f"from solution import {entry} as _candidate\n\n"
            f"def test_mbpp_{raw['task_id']}():\n"
            f"{body}\n"
        )
        tasks.append(
            EvaluationTask(
                task_id=f"mbpp/{raw['task_id']}",
                source="mbpp",
                prompt=raw["text"],
                entry_point=entry,
                test_code=test_code,
                canonical_solution=code,
                category="general",
                metadata={"license": "CC-BY-4.0", "origin": "google-research/mbpp"},
            )
        )
    if len(tasks) < limit:
        raise RuntimeError(f"MBPP 只找到 {len(tasks)} 道可用任务，少于 {limit}")
    return tasks


def _build_self() -> list[EvaluationTask]:
    return [
        EvaluationTask(
            task_id=item["task_id"],
            source="self",
            prompt=item["prompt"],
            entry_point=item["entry_point"],
            test_code=item["test_code"],
            canonical_solution=item["canonical_solution"],
            category="edge",
            metadata={"license": "project-internal"},
        )
        for item in SELF_TASKS
    ]


def _write_jsonl(path: Path, tasks: list[EvaluationTask]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for task in tasks:
            f.write(json.dumps(task.model_dump(), ensure_ascii=False) + "\n")


def _validate_task(task: EvaluationTask) -> str | None:
    """用官方测试跑参考实现，返回错误文本；通过则返回 None。"""
    with tempfile.TemporaryDirectory(prefix="evalcheck_") as tmp:
        work = Path(tmp)
        (work / "solution.py").write_text(task.canonical_solution, encoding="utf-8")
        (work / "test_solution.py").write_text(task.test_code, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(work)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            cwd=str(work),
        )
        if proc.returncode == 0:
            return None
        return (proc.stdout + "\n" + proc.stderr)[-1200:]


def ensure_raw() -> None:
    """官方原始文件缺失时自动下载，保证 clone 后仍可复现。"""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    for name, url in RAW_SOURCES.items():
        target = RAW_DIR / name
        if target.exists() and target.stat().st_size > 0:
            continue
        print(f"下载 {name} …")
        urllib.request.urlretrieve(url, target)
        if target.stat().st_size == 0:
            raise RuntimeError(f"{name} 下载为空")


def _validate_tasks(tasks: list[EvaluationTask], jobs: int) -> list[tuple[EvaluationTask, str]]:
    """并发校验参考实现；返回 [(任务, 错误文本)]，全部通过时为空。"""
    from concurrent.futures import ThreadPoolExecutor

    workers = max(1, min(jobs, len(tasks) or 1))
    if workers == 1:
        results = [(_task, _validate_task(_task)) for _task in tasks]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            errors = list(pool.map(_validate_task, tasks))
        results = list(zip(tasks, errors, strict=True))
    return [(task, error) for task, error in results if error]


def build(
    validate: bool,
    humaneval_limit: int = DEFAULT_HUMANEVAL,
    mbpp_limit: int = DEFAULT_MBPP,
    jobs: int = 4,
) -> None:
    ensure_raw()
    DATASET_DIR.mkdir(parents=True, exist_ok=True)
    groups = {
        "humaneval.jsonl": _build_humaneval(humaneval_limit),
        "mbpp.jsonl": _build_mbpp(mbpp_limit),
        "self10.jsonl": _build_self(),
    }
    failed = 0
    for name, tasks in groups.items():
        _write_jsonl(DATASET_DIR / name, tasks)
        print(f"{name}: {len(tasks)} 题")
        if validate:
            errors = _validate_tasks(tasks, jobs)
            for task, error in errors:
                failed += 1
                print(f"  [FAIL] {task.task_id}\n{error}")
            print(f"  校验完成：通过 {len(tasks) - len(errors)}/{len(tasks)}")
    if failed:
        raise SystemExit(f"{failed} 道任务的参考实现未通过官方测试")
    if validate:
        print("全部参考实现通过官方测试")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--validate", action="store_true", help="逐题运行官方测试验证参考实现")
    parser.add_argument(
        "--humaneval",
        type=int,
        default=DEFAULT_HUMANEVAL,
        help=f"HumanEval 取前 N 题（默认 {DEFAULT_HUMANEVAL}，最多 164）",
    )
    parser.add_argument(
        "--mbpp",
        type=int,
        default=DEFAULT_MBPP,
        help=f"MBPP 取前 N 个可用任务（默认 {DEFAULT_MBPP}）",
    )
    parser.add_argument("--jobs", type=int, default=4, help="校验时并发执行的 pytest 子进程数")
    args = parser.parse_args()
    build(
        validate=args.validate,
        humaneval_limit=args.humaneval,
        mbpp_limit=args.mbpp,
        jobs=args.jobs,
    )


if __name__ == "__main__":
    main()
