# 开题报告要求与实现对照

本表用于把开题报告中的功能要求落到具体代码、数据产物和验证命令，避免“文档写了但系统没有”。

| 开题报告要求 | 实现位置 | 验证证据 |
| --- | --- | --- |
| 会话结果可导出、可复现 | `services/export/export_service.py`、`api/routers/conversations.py` 的 `/api/conversations/{id}/export`、`web/api.js` 与 `web/app.js` 导出按钮 | `tests/test_export.py` 5 项；ZIP 含 `manifest.json`、`requirement.md`、`versions/round_XX_vYY/`、`final/`；`scope=latest/all` |
| HumanEval、MBPP 与自建任务集 | `evaluation/build_datasets.py`、`evaluation/datasets.py`、`evaluation/datasets/*.jsonl` | 50 + 50 + 10 = 110 题；`python -m evaluation.build_datasets --validate` 全部参考实现通过官方测试；`--humaneval/--mbpp/--jobs` 可扩到 164/974 |
| G1–G5 消融实验 | `evaluation/runner.py`、`evaluation/run_ablation.py`、`evaluation/metrics.py`、`evaluation/merge_results.py` | 每组语义固定；`--limit/--per-source/--offset/--groups/--samples/--output-dir/--resume` 可复现；任务级 bootstrap 95% CI、分来源汇总；G5=G4+仲裁 |
| 缺陷检出率与误报率 | `evaluation/build_defect_cases.py`、`evaluation/defect_eval.py`、`evaluation/run_defects.py` | `evaluation/defect_sets/cases.jsonl` 共 50 buggy + 50 clean；按行号 ±1 且视角一致匹配；FPR 只计阻断/主要；支持 `single/views/arbitration` 与 Wilson 95% CI |
| 实验数据持久化 | `evaluation/store.py` | MySQL `experiment_batches`、`experiment_runs`、`defect_metrics`；列名使用 `group_list`，避开保留字 `groups` |
| 三视角并行审查 | `prompts/chat_prompts.py`、`services/chat/chat_llm.py`、`graph/chat_graph.py` | spec/security/logic 三路 `ThreadPoolExecutor`；单路失败保留其余结果；三路全失败回退串行；`tests/test_parallel_review.py` 10 项 |
| 第四路仲裁 | `services/review/review_arbiter.py`、`prompts/chat_prompts.py`、`graph/chat_graph.py` | 同行 ±1 且问题相似度 ≥0.35、跨视角且严重度/类型冲突才触发；无冲突零调用；整组可判误报删除；非法裁决回退保留最严重一条；G5 消融开关 `REVIEW_ARBITRATION` |
| 静态工具并行 | `services/runtime/chat_workspace.py` | Ruff、Bandit、ast 三工具并行；`REVIEW_PARALLEL=0` 回退顺序执行 |
| 问题去重与定向修复 | `graph/chat_graph.py` 的 `_dedupe_review_items`、`_assemble_report` | 按“行号 + 问题类型”合并，保留更严重、描述更完整的一条；再过滤低置信度、评分 |
| FastAPI + SSE + 原生 Web | `main.py`、`api/deps.py`、`api/routers/`（system/auth/conversations/uploads/chat）、`api/schemas/`、`api/streaming.py`、`web/index.html`、`web/api.js`、`web/app.js`、`web/styles.css` | `GET /api/health` 返回 `status=ok`；首页 200，登录页与主界面正常；静态资源 `styles.css?v=20`、`api.js?v=1`、`app.js?v=23`；SSE `stage` 携带 `partial` 增量结果、前端逐行揭示；用户右/助手左；浏览器地址 `http://127.0.0.1:8000` |
| 用户登录与 JWT 鉴权 | `config/settings.py`、`api/deps.py`、`api/routers/auth.py`、`services/auth/security.py`、`services/auth/user_store.py`、`web/index.html`、`web/api.js`、`web/app.js`、`web/styles.css` | 注册/登录返回标准 HS256 JWT；bcrypt 哈希保存密码；`users` 表与 `chat_conversations.user_id` 在 MySQL 持久化；除健康检查与注册/登录外接口均需 Bearer Token；会话 CRUD 按用户隔离；前端登录/注册/账户设置/退出与 401 自动回登录；`tests/test_auth.py` 5 项 |
| 本地 Ollama 模型调用 | `config/settings.py`、`services/chat/chat_llm.py`、`api/routers/system.py`、`api/routers/chat.py`、`web/api.js`、`web/app.js` | `LLM_PROVIDER=ollama` 时走原生 `/api/chat`，无 Key 仍在线；未配置可用云端 Key 时自动回退 Ollama，`/api/health` 返回 `mode=local`、`fallback_to_ollama=true`；`tests/test_local_provider.py` 6 项 |
| MySQL 会话与过程留痕 | `services/chat/chat_memory.py`、`services/auth/user_store.py`、`evaluation/store.py` | 新建会话即落库并记录归属用户；刷新不丢失；实验批次与逐题/缺陷指标可写入 |
| 架构形式化 | `docs/architecture-formalization.md` | 架构图、状态机、状态定义、门禁公式、冲突组定义、职责矩阵与成本上界；与 `chat_graph.py`/`review_arbiter.py` 对齐 |
| README 与开题报告同步 | `README.md`、`evaluation/README.md`、`evaluation/datasets/SOURCES.md`、开题报告 DOCX | README 已覆盖导出、评测、消融、并行审查、仲裁、实验表、Ollama 接入与自动回退、登录/JWT 鉴权、135 项测试；开题报告已改为 FastAPI/MySQL/G1–G5/110 题/三路并行+仲裁 |

## 当前实验状态与未完成项

- 主实验（110 题 × G1–G4 × 3 采样）已完成：1320 条，无 FAILED；结果见
  `storage/results/main_v2_merged` 与 `docs/experiment-results.md`。
- G5 仲裁消融（110 题 × 3 采样）已完成：330 条，无 FAILED；Pass@1 91.82%，
  与 G4 91.52% 基本持平，逐题 6 胜 7 负 97 平。
- 缺陷集（50 buggy + 50 clean）× 3 采样 × 3 种审查路径已完成：
  `storage/results/defects_full_3s/{single,views,arbitration}`。三视角 Recall 96%、FPR 30%；
  仲裁 Recall 96%、FPR 32%，未进一步降低 FPR。
- 架构审计已消除 `services → prompts → services` 包级循环：`LANGUAGE_LABELS` 上移到
  `models/common.py`；AST 扫描当前包级循环为 0。
- 未完成项只剩跨模型同链路对比：本机 Ollama 单题 10+ 分钟，云端可用模型受限，当前
  只能保留 smoke，不能作为与主实验同规模的论文数据；已在 README 与实验文档中标注。
- 离线结果只用于链路验证，不作为论文结论；真实结果应以 `online_` 前缀批次为准。