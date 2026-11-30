# 评测数据来源

## HumanEval

- 来源：openai/human-eval
- 文件：`data/HumanEval.jsonl.gz`
- 下载：https://raw.githubusercontent.com/openai/human-eval/master/data/HumanEval.jsonl.gz
- 许可：MIT
- 使用方式：默认取前 50 题（可用 `--humaneval 164` 扩到全量）；`prompt + canonical_solution`
  作为参考实现，`test` 中的 `check(candidate)` 包成 pytest 用例。

## MBPP

- 来源：google-research/google-research，`mbpp/`
- 文件：`mbpp.jsonl`
- 下载：https://raw.githubusercontent.com/google-research/google-research/master/mbpp/mbpp.jsonl
- 许可：CC-BY-4.0（以官方仓库声明为准）
- 使用方式：选择单一顶层函数、无额外 setup、官方断言非空的前 50 题作为默认子集
  （可用 `--mbpp 974` 扩到全量）。

## 固定子集与复现

- `humaneval.jsonl`：50 题；`mbpp.jsonl`：50 题；`self10.jsonl`：10 题，共 110 题。
- `raw/` 下的官方原始文件体积较大，已加入 `.gitignore`；`python -m evaluation.build_datasets`
  在文件缺失时会根据上表 URL 自动下载。
- 官方测试是唯一判据；`python -m evaluation.build_datasets --validate` 会逐题运行参考实现。
