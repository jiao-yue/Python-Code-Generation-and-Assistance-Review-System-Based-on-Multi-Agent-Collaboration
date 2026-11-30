"""命令行入口：运行 G1–G5 消融实验并导出报告。

示例：
    # 3 题 dry-run，先验证全链路和费用
    python -m evaluation.run_ablation --limit 3

    # 全量 110 题 × 5 组 × 3 次采样，并逐题落盘（中断后可续跑）
    python -m evaluation.run_ablation --samples 3 --output-dir storage/results/ablation_main
    python -m evaluation.run_ablation --samples 3 --output-dir storage/results/ablation_main \
        --resume

    # 分层 pilot：HumanEval/MBPP/自建各取 2 题
    python -m evaluation.run_ablation --per-source 2 --groups G1,G4
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from config import settings
from evaluation.datasets import load_tasks
from evaluation.metrics import (
    aggregate_by_source,
    aggregate_runs,
    dump_summary_json,
    to_markdown,
    to_source_markdown,
    write_detail_csv,
    write_runs_jsonl,
    write_source_csv,
    write_summary_csv,
)
from evaluation.runner import GROUP_LABELS, GROUPS, ExperimentRunner
from evaluation.schema import EvaluationRun


def _parse_groups(value: str) -> list[str]:
    groups = [item.strip().upper() for item in value.split(",") if item.strip()]
    invalid = [group for group in groups if group not in GROUPS]
    if invalid:
        raise SystemExit(f"未知分组：{invalid}；可选 {GROUPS}")
    return groups


def _load_partial(path: Path) -> list[EvaluationRun]:
    """读取逐题落盘的中间结果；坏行直接跳过，避免中断后无法续跑。"""
    if not path.exists():
        return []
    runs: list[EvaluationRun] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            runs.append(EvaluationRun.model_validate_json(line))
        except Exception:
            continue
    return runs


def _append_run(path: Path, run: EvaluationRun) -> None:
    """逐题追加写入，长实验中途失败也不会丢掉已完成的结果。"""
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(run.model_dump_json() + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="运行 G1–G5 消融实验")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 道题（dry-run 用）")
    parser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="跳过前 N 道题；配合 --limit 可把同一来源切成多个分片并行跑",
    )
    parser.add_argument("--source", choices=["humaneval", "mbpp", "self"], default=None)
    parser.add_argument(
        "--per-source",
        type=int,
        default=None,
        help="分层抽样：HumanEval/MBPP/自建各取前 N 题（与 --source/--offset 互斥）",
    )
    parser.add_argument("--groups", default=",".join(GROUPS), help="G1,G2,G3,G4,G5 的子集")
    parser.add_argument("--samples", type=int, default=1, help="每题采样次数；默认 1")
    parser.add_argument(
        "--output-dir", default="", help="结果目录；默认 storage/results/ablation_时间"
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="从已有 partial 文件续跑（必须同时指定 --output-dir）",
    )
    parser.add_argument("--keep-workspace", action="store_true", help="保留临时工程便于排查")
    parser.add_argument("--no-db", action="store_true", help="不写 MySQL 实验表")
    args = parser.parse_args()

    if args.resume and not args.output_dir:
        raise SystemExit("--resume 必须同时指定 --output-dir，才能定位已有中间结果")

    groups = _parse_groups(args.groups)
    if args.per_source:
        if args.source or args.offset:
            raise SystemExit("--per-source 不能与 --source/--offset 同时使用")
        tasks = []
        for source in ("humaneval", "mbpp", "self"):
            tasks.extend(load_tasks(source=source, limit=None)[: args.per_source])
    else:
        tasks = load_tasks(source=args.source, limit=None)
    if args.per_source is None:
        if args.offset:
            tasks = tasks[args.offset:]
        if args.limit is not None:
            tasks = tasks[: args.limit]
    if not tasks:
        raise SystemExit("没有加载到任务")

    runner = ExperimentRunner(keep_workspace=args.keep_workspace)
    offline = bool(runner.llm.offline)
    mode_tag = "offline" if offline else "online"
    provider = getattr(runner.llm, "provider", settings.LLM_PROVIDER)
    model = getattr(runner.llm, "model", settings.LLM_MODEL)
    if offline:
        print("[警告] 当前为离线 Mock 模式，结果只用于链路验证，不能作为论文实验数据。")
    print(
        f"provider={provider} model={model} temperature={settings.LLM_TEMPERATURE} "
        f"max_tokens={runner.llm.max_tokens}"
    )
    print(f"任务 {len(tasks)} 道 × 分组 {groups} × 采样 {max(1, args.samples)} 次")
    if args.offset:
        print(f"分片偏移：跳过前 {args.offset} 道题")
    print("分组说明：" + "；".join(f"{g}={GROUP_LABELS[g]}" for g in groups))

    started_at = datetime.now()
    timestamp = started_at.strftime("%Y%m%d_%H%M%S")
    output_dir = (
        Path(args.output_dir)
        if args.output_dir
        else settings.RESULTS_DIR / f"ablation_{timestamp}"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    partial_path = output_dir / "ablation_runs.partial.jsonl"

    runs: list[EvaluationRun] = []
    done: set[tuple[str, str, int]] = set()
    excluded_failed = 0
    if args.resume:
        loaded = _load_partial(partial_path)
        # 外部故障（如 API 402）会写成 FAILED；不能把它当成“已完成”跳过，
        # 否则续跑永远补不回来。只把 COMPLETED/BEST_EFFORT 视为有效结果。
        runs = [run for run in loaded if run.status != "FAILED"]
        excluded_failed = len(loaded) - len(runs)
        done = {(run.task_id, run.group, run.sample_idx) for run in runs}
        print(
            f"续跑：有效结果 {len(runs)} 条，忽略 FAILED {excluded_failed} 条；"
            "对应任务将重新执行"
        )
    elif partial_path.exists():
        partial_path.unlink()

    meta_path = output_dir / "run_meta.json"
    meta = {
        "provider": provider,
        "model": model,
        "temperature": settings.LLM_TEMPERATURE,
        "max_tokens": runner.llm.max_tokens,
        "offline": offline,
        "groups": groups,
        "samples": max(1, args.samples),
        "n_tasks": len(tasks),
        "tasks_by_source": {
            source: sum(1 for task in tasks if task.task_id.startswith(f"{source}/"))
            for source in ("humaneval", "mbpp", "self")
        },
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": "",
        "segments": [],
        "output_dir": str(output_dir),
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    for sample_idx in range(max(1, args.samples)):
        if args.samples > 1:
            print(f"\n=== 采样 {sample_idx + 1}/{args.samples} ===")
        for task in tasks:
            for group in groups:
                key = (task.task_id, group, sample_idx)
                if key in done:
                    continue
                segment_started = time.perf_counter()
                try:
                    result = runner.run_task_group(task, group, sample_idx)
                except Exception as exc:  # 单题失败不能中断整批实验
                    result = EvaluationRun(
                        task_id=task.task_id,
                        group=group,
                        sample_idx=sample_idx,
                        status="FAILED",
                        error=f"{type(exc).__name__}: {exc}",
                        test_code=task.test_code,
                    )
                result.transcript.append(
                    {
                        "event": "elapsed",
                        "seconds": round(time.perf_counter() - segment_started, 3),
                    }
                )
                runs.append(result)
                done.add(key)
                _append_run(partial_path, result)
                print(
                    f"[{group}] {task.task_id}: status={result.status} "
                    f"pass_before={result.pass_at_1_before:.0f} "
                    f"pass_after={result.pass_at_1_after:.0f} "
                    f"rounds={result.repair_rounds} "
                    f"error={result.error[:80]}",
                    flush=True,
                )

    # 汇总只统计真实跑完的样本；FAILED 是外部故障（余额/网络），计入 0 会污染均值。
    failed_total = sum(1 for run in runs if run.status == "FAILED")
    runs = [run for run in runs if run.status != "FAILED"]
    if failed_total:
        print(f"[警告] 本轮有 {failed_total} 条 FAILED 未计入汇总，详见 partial 文件")
    summaries = aggregate_runs(runs)
    source_rows = aggregate_by_source(runs)
    write_summary_csv(summaries, output_dir / "ablation_summary.csv")
    write_source_csv(source_rows, output_dir / "ablation_by_source.csv")
    write_detail_csv(runs, output_dir / "ablation_detail.csv")
    write_runs_jsonl(runs, output_dir / "ablation_runs.jsonl")
    dump_summary_json(summaries, output_dir / "ablation_summary.json")
    report_title = f"消融实验结果（{timestamp}）"
    if offline:
        report_title += "（离线 Mock，不可作论文数据）"
    (output_dir / "ablation_report.md").write_text(
        to_markdown(summaries, title=report_title)
        + "\n"
        + to_source_markdown(source_rows, title="分来源结果"),
        encoding="utf-8",
    )

    meta["finished_at"] = datetime.now().isoformat(timespec="seconds")
    meta["n_runs"] = len(runs)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.no_db:
        try:
            from evaluation.store import save_experiment_batch

            batch_id = save_experiment_batch(
                name=f"{mode_tag}_ablation_{timestamp}",
                groups=groups,
                tasks_count=len(tasks),
                notes=(
                    f"mode={mode_tag}; model={model}; temp={settings.LLM_TEMPERATURE}; "
                    f"samples={args.samples}; source={args.source or 'all'}"
                ),
                runs=runs,
                summaries=summaries,
                output_dir=str(output_dir),
            )
            if batch_id:
                print(f"MySQL 实验批次已保存：batch_id={batch_id}")
            else:
                print("MySQL 不可用，报告已保存为文件。")
        except Exception as exc:  # 数据库失败不应丢掉已经生成的 CSV
            print(f"[警告] 实验数据入库失败，保留 CSV：{type(exc).__name__}: {exc}")

    print(f"\n结果目录：{output_dir}")
    print(to_markdown(summaries))


if __name__ == "__main__":
    main()
