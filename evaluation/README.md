# 评测与消融子系统

本目录用于复现开题报告中的实验，不参与 Web 主链路的运行时依赖。

> **当前状态（2026-11-30）**：110 题 × G1–G4 × 3 采样（1320 条）、G5 × 3 采样（330 条）与缺陷集
> 50+50×3 采样均已完成，无 FAILED。结果表与 CI 见 **[../docs/experiment-results.md](../docs/experiment-results.md)**；
> 原始数据在 `storage/results/{main_v2_merged,g5_merged,defects_full_3s}`。
> 若中断，可用 `scripts/resume_main_experiment.ps1` 或下面的 `--resume` 命令续跑。

## 任务集

| 文件 | 数量 | 说明 |
| --- | ---: | --- |
| `datasets/humaneval.jsonl` | 50 | OpenAI HumanEval 固定子集（可用 `--humaneval 164` 扩到全量） |
| `datasets/mbpp.jsonl` | 50 | Google MBPP 固定子集（可用 `--mbpp 974` 扩到全量） |
| `datasets/self10.jsonl` | 10 | 自建任务，覆盖空值、边界、字符串、搜索等场景 |
| `defect_sets/cases.jsonl` | 100 | 50 个注入缺陷（40 logic + 5 spec + 5 security）+ 50 个 clean 对照 |

官方数据只作为评测输入，不作为系统运行时数据。HumanEval 采用 MIT 许可，MBPP 采用
CC-BY-4.0 许可；来源与下载地址见 `datasets/SOURCES.md`。

## 复现命令

```powershell
# 重建 110 道题并逐题验证参考实现（raw 缺失时自动下载）
python -m evaluation.build_datasets --validate

# 3 题 dry-run，先确认链路与费用
python -m evaluation.run_ablation --limit 3

# 主实验 110 题 × G1–G4 × 3 采样
python -m evaluation.run_ablation --groups G1,G2,G3,G4 --samples 3 --output-dir storage/results/main

# 中断后续跑（按 task/group/sample 跳过已完成项）
python -m evaluation.run_ablation --groups G1,G2,G3,G4 --samples 3 --output-dir storage/results/main --resume

# G5 单独跑，避免与主实验的 resume 混在一起
python -m evaluation.run_ablation --groups G5 --samples 3 --output-dir storage/results/g5

# 分片并行：按来源切 17/17/16，自建 10 题单独一片
python -m evaluation.run_ablation --source humaneval --offset 0 --limit 17 ...

# 合并分片并重算汇总
python -m evaluation.merge_results --inputs <各分片 ablation_runs.jsonl> \
    --output-dir storage/results/main_merged

# 缺陷评测 dry-run / 全量（单次、三视角、仲裁）
python -m evaluation.run_defects --buggy-limit 2 --clean-limit 2
python -m evaluation.run_defects --samples 3 --review-mode single
python -m evaluation.run_defects --samples 3 --review-mode views
python -m evaluation.run_defects --samples 3 --review-mode arbitration

# 跨模型同链路 pilot（受本地模型速度限制，建议小子集并标注 pilot）
python -m evaluation.cross_model --models deepseek,doubao,ollama \
    --source humaneval --limit 5 --groups G1,G4 --samples 1
```

`FORCE_MOCK=1` 时只验证实验骨架，不产生可用的论文数据。

## 输出

- `storage/results/ablation_<时间>/ablation_summary.csv`：分组汇总（含 95% CI、采样数、波动）；
- `ablation_by_source.csv`：按 HumanEval / MBPP / 自建拆分；
- `ablation_detail.csv`：逐题结果；
- `ablation_runs.jsonl`：含代码与逐轮 transcript 的原始记录；
- `ablation_report.md`：可直接贴入论文/README 的表格；
- `run_meta.json`：provider/model/temperature/max_tokens/任务分布/起止时间；
- `storage/results/defects_<时间>/defect_metrics.csv`、`defect_report.md`、`run_meta.json`。

默认同时写入 MySQL：

- `experiment_batches`：批次元信息；
- `experiment_runs`：消融逐题结果；
- `defect_metrics`：规则/LLM/联合审查的 Recall 与 FPR。

## 指标口径

- Pass@1：官方测试全部通过记 1；多次采样先按题聚合，再对题目求宏平均；
- 95% CI：任务级 bootstrap（2000 次、固定种子 `20261129`）；
- 可运行率：pytest 能收集并执行至少一个用例；
- 测试通过率：全部测试用例的加权通过率；
- 平均修复轮次：进入修复循环后的平均轮数；
- 收敛率：最终全部通过的任务比例；
- 跨采样波动：各采样批次指标的总体标准差 `run_std`；
- Recall：缺陷标签被“行号 ±1 且同视角”命中；用例级 Wilson 95% CI；
- FPR：clean 用例出现阻断/主要问题的比例，纯次要风格建议不计；Wilson 95% CI；
- 分视角召回：logic/spec/security 三类标签的平均检出概率。

## 设计约束

1. 官方测试是唯一判据，模型生成的测试不会替换官方测试；
2. G4/G5 直接调用生产 LangGraph，通过 `confirmed_override` 与 `test_code_override`
   跳过需求改写并锁定官方测试；
3. G1–G3 使用同一生成结果，差异只来自审核/修复组件，避免采样噪声；
4. G4 显式关闭第四路仲裁，G5 打开仲裁，二者只差一个变量；
5. 单题失败不会中断整批实验，失败原因写入 `status/error`；
6. 主实验支持 `--resume`；`FAILED` 行（API 余额/网络等外部故障）不会被当作已完成，
   续跑时会重新执行，汇总与分片合并也会剔除这些行。
