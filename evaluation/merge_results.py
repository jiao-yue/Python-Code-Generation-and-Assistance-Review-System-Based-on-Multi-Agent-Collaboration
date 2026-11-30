"""合并多个分片实验的逐题结果并重新出报告。

为什么需要：
    110 题 × 4 组 × 3 次采样串行要跑十几个小时。把题目按来源/区间切成若干分片，
    每个分片独立进程跑（互不影响），最后用本脚本合并成一份同口径报告。

用法：
    python -m evaluation.merge_results \
        --inputs storage/results/main/he_0.jsonl storage/results/main/he_1.jsonl \
        --output-dir storage/results/main_merged
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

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
from evaluation.schema import EvaluationRun


def load_runs(paths: list[Path]) -> list[EvaluationRun]:
    """按 (任务, 分组, 采样) 去重；有效结果优先于 FAILED，同状态以后出现的为准。

    外部故障（API 余额/网络）产生的 FAILED 不能覆盖已经成功的结果，也不能进入汇总。
    """
    by_key: dict[tuple[str, str, int], EvaluationRun] = {}
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            run = EvaluationRun.model_validate_json(line)
            key = (run.task_id, run.group, run.sample_idx)
            existing = by_key.get(key)
            if run.status == "FAILED" and existing is not None:
                continue
            by_key[key] = run
    runs = [run for run in by_key.values() if run.status != "FAILED"]
    return sorted(runs, key=lambda run: (run.group, run.task_id, run.sample_idx))


def main() -> None:
    parser = argparse.ArgumentParser(description="合并分片消融结果")
    parser.add_argument("--inputs", nargs="+", required=True, help="各分片的 ablation_runs.jsonl")
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--title", default="消融实验结果（分片合并）")
    parser.add_argument(
        "--sample-index",
        type=int,
        default=None,
        help="只保留指定采样序号（例如主实验余额中断时，用 0 导出一份可用的单采样结果）",
    )
    args = parser.parse_args()

    paths = [Path(item) for item in args.inputs]
    missing = [str(path) for path in paths if not path.exists()]
    if missing:
        raise SystemExit(f"输入文件不存在：{missing}")
    runs = load_runs(paths)
    if args.sample_index is not None:
        runs = [run for run in runs if run.sample_idx == args.sample_index]
    if not runs:
        raise SystemExit("没有读到任何运行结果")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    summaries = aggregate_runs(runs)
    source_rows = aggregate_by_source(runs)
    write_summary_csv(summaries, output_dir / "ablation_summary.csv")
    write_source_csv(source_rows, output_dir / "ablation_by_source.csv")
    write_detail_csv(runs, output_dir / "ablation_detail.csv")
    write_runs_jsonl(runs, output_dir / "ablation_runs.jsonl")
    dump_summary_json(summaries, output_dir / "ablation_summary.json")
    (output_dir / "ablation_report.md").write_text(
        to_markdown(summaries, title=args.title)
        + "\n"
        + to_source_markdown(source_rows),
        encoding="utf-8",
    )
    (output_dir / "merge_meta.json").write_text(
        json.dumps(
            {
                "inputs": [str(path) for path in paths],
                "n_runs": len(runs),
                "n_tasks": len({run.task_id for run in runs}),
                "groups": sorted({run.group for run in runs}),
                "samples": sorted({run.sample_idx for run in runs}),
                "sample_filter": args.sample_index,
                "merged_at": datetime.now().isoformat(timespec="seconds"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"已合并 {len(paths)} 个分片、{len(runs)} 条结果 -> {output_dir}")
    print(to_markdown(summaries))


if __name__ == "__main__":
    main()
