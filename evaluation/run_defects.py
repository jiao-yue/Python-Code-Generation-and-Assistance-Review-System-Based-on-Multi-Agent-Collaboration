"""命令行入口：运行缺陷检出率与误报率评测。

示例：
    python -m evaluation.run_defects --limit 6         # 快速冒烟
    python -m evaluation.run_defects --samples 3       # 论文口径：3 次采样
    python -m evaluation.run_defects --buggy-limit 10 --clean-limit 10
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from config import settings
from evaluation.defect_eval import (
    REVIEW_MODES,
    evaluate_defects,
    load_cases,
    select_cases,
    to_markdown,
    write_metrics_csv,
    write_metrics_json,
)
from services.chat.chat_llm import ChatLLMService


def main() -> None:
    parser = argparse.ArgumentParser(description="评估规则/LLM/联合审查的 Recall 与 FPR")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 个用例（dry-run 用）")
    parser.add_argument("--buggy-limit", type=int, default=None, help="只跑前 N 个缺陷用例")
    parser.add_argument("--clean-limit", type=int, default=None, help="只跑前 N 个干净用例")
    parser.add_argument("--samples", type=int, default=1, help="每个用例重复审查次数")
    parser.add_argument(
        "--review-mode",
        choices=REVIEW_MODES,
        default="arbitration",
        help="LLM 审查路径：single=单次，views=三视角，arbitration=三视角+第四路仲裁",
    )
    parser.add_argument("--output-dir", default="", help="结果目录；默认按时间戳生成")
    parser.add_argument("--keep-workspace", action="store_true")
    parser.add_argument("--no-db", action="store_true")
    args = parser.parse_args()

    cases = load_cases(limit=args.limit)
    cases = select_cases(cases, args.buggy_limit, args.clean_limit)
    if not cases:
        raise SystemExit("没有加载到缺陷用例")

    service = ChatLLMService()
    offline = bool(service.offline)
    provider = getattr(service, "provider", settings.LLM_PROVIDER)
    model = getattr(service, "model", settings.LLM_MODEL)
    mode_tag = "offline" if offline else "online"
    buggy = sum(1 for case in cases if not case.clean)
    clean = len(cases) - buggy
    print(
        f"缺陷用例 {len(cases)} 个（buggy={buggy}, clean={clean}）× 采样 {max(1, args.samples)} 次"
    )
    print(f"provider={provider} model={model} temperature={settings.LLM_TEMPERATURE}")
    print(f"LLM 审查路径：{args.review_mode}")
    if offline:
        print("[警告] 当前为离线 Mock 模式，LLM 指标只用于链路验证，不能作为论文实验数据。")

    started_at = datetime.now()
    metrics = evaluate_defects(
        cases,
        llm=service,
        keep_workspace=args.keep_workspace,
        samples=args.samples,
        review_mode=args.review_mode,
    )
    timestamp = started_at.strftime("%Y%m%d_%H%M%S")
    output_dir = (
        Path(args.output_dir)
        if args.output_dir
        else settings.RESULTS_DIR / f"defects_{timestamp}"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    write_metrics_json(metrics, output_dir / "defect_metrics.json")
    write_metrics_csv(metrics, output_dir / "defect_metrics.csv")
    report = to_markdown(metrics)
    if offline:
        report = report.replace(
            "# 缺陷检出率与误报率\n",
            "# 缺陷检出率与误报率（离线 Mock，不可作论文数据）\n",
        )
    (output_dir / "defect_report.md").write_text(report, encoding="utf-8")
    (output_dir / "run_meta.json").write_text(
        json.dumps(
            {
                "provider": provider,
                "model": model,
                "temperature": settings.LLM_TEMPERATURE,
                "offline": offline,
                "samples": max(1, args.samples),
                "review_mode": args.review_mode,
                "n_buggy": buggy,
                "n_clean": clean,
                "started_at": started_at.isoformat(timespec="seconds"),
                "finished_at": datetime.now().isoformat(timespec="seconds"),
                "output_dir": str(output_dir),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    if not args.no_db:
        try:
            from evaluation.store import save_defect_batch

            batch_id = save_defect_batch(
                name=f"{mode_tag}_defects_{timestamp}",
                cases_count=len(cases),
                notes=(
                    f"mode={mode_tag}; review={args.review_mode}; model={model}; "
                    f"temp={settings.LLM_TEMPERATURE}; samples={args.samples}; limit={args.limit}"
                ),
                metrics=metrics,
                output_dir=str(output_dir),
            )
            if batch_id:
                print(f"MySQL 缺陷评测已保存：batch_id={batch_id}")
        except Exception as exc:
            print(f"[警告] 缺陷评测入库失败：{type(exc).__name__}: {exc}")
    print(f"结果目录：{output_dir}")
    print(report)


if __name__ == "__main__":
    main()
