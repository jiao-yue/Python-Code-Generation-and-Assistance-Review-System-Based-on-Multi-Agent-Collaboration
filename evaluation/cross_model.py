"""跨模型同链路对比实验。

为什么用子进程：
    项目配置（config.settings）在导入时就读取环境变量，进程内改环境变量不会生效。
    每个模型用独立子进程启动 `evaluation.run_ablation`，通过环境变量指定
    LLM_PROVIDER / LLM_MODEL / LLM_TEMPERATURE，既不改代码也不互相污染。

示例：
    # 先冒烟 2 题，确认三个模型都能跑通、估算费用
    python -m evaluation.cross_model --limit 2 --samples 1

    # 正式对比：2 个云端模型 + 本地 Ollama，110 题，G1 与 G4 各 3 次采样
    python -m evaluation.cross_model --models deepseek,doubao,ollama --samples 3
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from config import settings
from evaluation.schema import GroupSummary

# 模型标识 -> (provider, model, 展示名)
MODEL_PROFILES: dict[str, tuple[str, str, str]] = {
    "deepseek": ("deepseek", "deepseek-chat", "DeepSeek-Chat"),
    "doubao": ("doubao", settings.DOUBAO_ENDPOINT_ID or "deepseek-v4-pro-ga-260813", "豆包/方舟"),
    "ollama": ("ollama", settings.OLLAMA_MODEL, f"Ollama-{settings.OLLAMA_MODEL}"),
}


def _ollama_available(model: str) -> tuple[bool, str]:
    """检查本地 Ollama 是否启动、模型是否存在。"""
    try:
        with urllib.request.urlopen(f"{settings.OLLAMA_BASE_URL}/api/tags", timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return False, f"Ollama 不可达：{type(exc).__name__}"
    names = [item.get("name", "") for item in payload.get("models", [])]
    if not names:
        return False, "Ollama 已启动但没有可用模型"
    # qwen3.5:4b 与 qwen3.5:4b-latest 视为同一模型
    if any(name == model or name.split(":")[0] == model.split(":")[0] for name in names):
        return True, ""
    return False, f"本地未找到模型 {model}，现有：{', '.join(names[:5])}"


def _availability(name: str) -> tuple[bool, str]:
    provider, model, _label = MODEL_PROFILES[name]
    if provider == "deepseek":
        reason = "" if settings.DEEPSEEK_API_KEY else "缺少 DEEPSEEK_API_KEY"
        return (bool(settings.DEEPSEEK_API_KEY), reason)
    if provider == "doubao":
        reason = "" if settings.DOUBAO_API_KEY else "缺少 DOUBAO_API_KEY"
        return (bool(settings.DOUBAO_API_KEY), reason)
    return _ollama_available(model)


def _run_one(
    name: str,
    output_dir: Path,
    groups: str,
    samples: int,
    limit: int | None,
    source: str | None,
    temperature: float,
    extra_args: list[str],
    per_source: int | None = None,
) -> int:
    provider, model, _label = MODEL_PROFILES[name]
    env = os.environ.copy()
    env.update(
        {
            "LLM_PROVIDER": provider,
            "LLM_MODEL": model,
            "LLM_TEMPERATURE": str(temperature),
            "FORCE_MOCK": "0",
        }
    )
    if provider == "doubao":
        env["DOUBAO_ENDPOINT_ID"] = model
    command = [
        sys.executable,
        "-m",
        "evaluation.run_ablation",
        "--output-dir",
        str(output_dir),
        "--groups",
        groups,
        "--samples",
        str(samples),
        "--no-db",
    ]
    if per_source:
        command.extend(["--per-source", str(per_source)])
    elif limit:
        command.extend(["--limit", str(limit)])
    if source:
        command.extend(["--source", source])
    command.extend(extra_args)
    print(f"\n===== 运行 {_label}（{provider}/{model}）=====", flush=True)
    started = time.perf_counter()
    proc = subprocess.run(command, cwd=settings.BASE_DIR, env=env, check=False)
    elapsed = time.perf_counter() - started
    print(
        f"===== {_label} 结束：exit={proc.returncode}，耗时 {elapsed / 60:.1f} 分钟 =====",
        flush=True,
    )
    return proc.returncode


def _read_summary(output_dir: Path) -> list[GroupSummary]:
    path = output_dir / "ablation_summary.json"
    if not path.exists():
        return []
    return [GroupSummary.model_validate(item) for item in json.loads(path.read_text("utf-8"))]


def _write_report(rows: list[dict], skipped: list[dict], output_dir: Path, title: str) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "cross_model_summary.csv"
    fields = [
        "model",
        "provider",
        "group",
        "n_tasks",
        "n_samples",
        "pass_at_1_before",
        "pass_at_1_after",
        "ci_low",
        "ci_high",
        "delta",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    lines = [f"# {title}\n"]
    lines.append(
        "| 模型 | 分组 | 任务数 | 采样数 | Pass@1（前） | Pass@1（后） [95% CI] | 提升 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    lines.extend(
        f"| {row['model']} | {row['group']} | {row['n_tasks']} | {row['n_samples']} | "
        f"{row['pass_at_1_before']:.4f} | {row['pass_at_1_after']:.4f} "
        f"[{row['ci_low']:.4f}, {row['ci_high']:.4f}] | {row['delta']:+.4f} |"
        for row in rows
    )
    if skipped:
        lines.append("\n## 未参与对比的模型\n")
        lines.extend(f"- {item['model']}：{item['reason']}" for item in skipped)
    lines.append(
        "\n> 口径：同一链路、同一题目、同一温度；每个模型独立进程运行，"
        "互不共享上下文；CI 为任务级 bootstrap 95% 区间。"
    )
    (output_dir / "cross_model_report.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="跨模型同链路对比")
    parser.add_argument(
        "--models",
        default="deepseek,doubao,ollama",
        help="逗号分隔的模型标识：deepseek,doubao,ollama",
    )
    parser.add_argument("--limit", type=int, default=None, help="每个模型只跑前 N 题")
    parser.add_argument(
        "--per-source",
        type=int,
        default=None,
        help="分层 pilot：HumanEval/MBPP/自建各取 N 题（跨模型小样本对比用）",
    )
    parser.add_argument("--samples", type=int, default=1)
    parser.add_argument("--groups", default="G1,G4")
    parser.add_argument("--source", choices=["humaneval", "mbpp", "self"], default=None)
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--output-dir", default="")
    parser.add_argument(
        "--extra",
        default="",
        help="透传给 run_ablation 的额外参数（空格分隔），如 --keep-workspace",
    )
    args = parser.parse_args()

    names = [item.strip().lower() for item in args.models.split(",") if item.strip()]
    unknown = [name for name in names if name not in MODEL_PROFILES]
    if unknown:
        raise SystemExit(f"未知模型：{unknown}；可选 {list(MODEL_PROFILES)}")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = (
        Path(args.output_dir)
        if args.output_dir
        else settings.RESULTS_DIR / f"cross_model_{timestamp}"
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    skipped: list[dict] = []
    extra_args = args.extra.split() if args.extra else []
    for name in names:
        available, reason = _availability(name)
        if not available:
            print(f"[跳过] {name}：{reason}")
            skipped.append({"model": name, "reason": reason})
            continue
        model_dir = output_dir / name
        code = _run_one(
            name,
            model_dir,
            args.groups,
            max(1, args.samples),
            args.limit,
            args.source,
            args.temperature,
            extra_args,
            args.per_source,
        )
        summaries = _read_summary(model_dir)
        if code != 0 or not summaries:
            skipped.append(
                {"model": name, "reason": f"运行失败或无汇总结果（exit={code}）"}
            )
            continue
        provider, model, label = MODEL_PROFILES[name]
        rows.extend(
            {
                "model": label,
                "provider": provider,
                "group": item.group,
                "n_tasks": item.n_tasks,
                "n_samples": item.n_samples,
                "pass_at_1_before": item.pass_at_1_before,
                "pass_at_1_after": item.pass_at_1_after,
                "ci_low": item.pass_at_1_after_ci_low,
                "ci_high": item.pass_at_1_after_ci_high,
                "delta": round(item.pass_at_1_after - item.pass_at_1_before, 4),
            }
            for item in summaries
        )

    title = f"跨模型同链路对比（{timestamp}）"
    _write_report(rows, skipped, output_dir, title)
    print(f"\n结果目录：{output_dir}")
    print((output_dir / "cross_model_report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
