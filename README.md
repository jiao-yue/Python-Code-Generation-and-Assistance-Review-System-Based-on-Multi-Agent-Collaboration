# 基于多智能体协同的 Python 代码生成与辅助审查系统

一套以“**确定性静态工具 + 多智能体 LLM + 可执行测试 + RAG 规范检索**”为核心的代码生成与审查系统，
在原有 Python 单函数链路上扩展 Python / Java / C / HTML 多语言、多文件小型项目生成能力。

- **多语言生成**：按需求自动识别并生成 Python、Java、C、HTML（含 CSS/JavaScript）代码；
- **多文件项目**：不局限于单个函数，可生成 2~12 个文件的小型工程，附带 README、入口文件与运行命令；
- **生成闭环**：需求确认 → 需求不明确时中断提问 → 按需求契约生成代码/项目 → 静态工具与 LLM 联合审核
  → 按语言执行 pytest/javac/gcc/HTML 静态检查 → 未通过时定向修复；
- **只审核代码**：粘贴已有代码（可附测试），只做静态审核与测试，不生成、不改动用户代码；也可直接和智能体聊天、连续追问；
- **智能对话融合**：不单设“智能对话”入口，智能体对话已融入“代码生成”和“只审核代码”两个模式，可直接正常聊天、问问题；系统自动分辨普通聊天询问与代码需求——聊天直接回复，代码需求按当前模式进入生成/审核或给出切换提示；
- **账户登录与数据隔离**：参考常见系统登录流程提供注册、登录、个人资料修改与改密；账号密码使用 **JWT（HS256）** 鉴权，用户资料与会话归属保存到 **MySQL**，每个用户只能查看、重命名、删除和导出自己的对话；前端自动保存登录态，所有请求统一携带 Bearer Token；
- **附件材料**：上传 Word、Excel、PDF、图片或文本/代码附件，可用于当前对话，也可显式导入 RAG 知识库；
  原始文件按完整字节 MD5 去重，图片与扫描 PDF 使用本地 OCR 提取文字。

后端用 **FastAPI** 搭建，核心流程由 **LangGraph** 状态图编排，提示词采用 **few-shot 示例模式**，
结果以 **SSE 增量流式**返回：每个节点完成即推送当前进度（`partial`），前端边收边逐行揭示，
收尾后切换为完整答案；会话与每轮消息持久化到 **MySQL**（新建即落库、刷新不丢失、
删除即同步删库、消息编号连续无空洞）。前端为仿豆包聊天界面：用户消息在右、助手答案在左，
答案为 Markdown 富文本（标题、列表、代码块、表格），纯文字、无图片/logo，无需 Node 构建。

---

## 快速使用

完整分步说明、模型切换、附件示例和故障排查见 **[项目使用手册](docs/user-manual.md)**。

### 1. 安装并配置

```powershell
cd "项目根目录"
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

在 `.env` 中配置 MySQL 口令和一种模型服务。默认使用 DeepSeek；未填写可用的云端 API Key 时会自动回退到本机 Ollama。使用本机 Ollama 时可显式设置：

```env
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3.5:4b
REVIEW_PARALLEL=0
```

登录鉴权使用 `JWT_SECRET_KEY` 签名（生产环境务必替换为随机长密钥，并可通过 `JWT_EXPIRE_MINUTES` 调整 Token 有效期，默认 7 天）；密码仅以 bcrypt 哈希形式保存在 MySQL `users` 表。

暂时没有模型服务或需要固定演示结果时可设置 `FORCE_MOCK=1` 显式离线演示；修改 `.env` 后需重启服务。

### 2. 启动系统

```powershell
python main.py --host 127.0.0.1 --port 8000
```

浏览器打开 `http://127.0.0.1:8000/`，首次访问会进入登录页：点击“注册”填写用户名、密码（显示名称与邮箱可选），注册成功后会自动登录并进入主界面；之后可用同一账号登录，浏览器刷新会自动恢复登录态。侧边栏底部显示当前用户，可打开“设置”修改资料或密码，或点击“退出”切换账号。

可通过 `http://127.0.0.1:8000/api/health` 检查模型、MySQL 和 RAG 状态（健康检查无需登录）。

### 3. 聊天、生成或审核代码

- **账户与历史**：登录后新建对话会立即保存到当前用户名下；左侧历史列表只展示自己的会话，支持重命名、继续查看、删除与导出 ZIP，不同账号之间互相不可见。
- **代码生成（默认）**：新建对话后直接输入任何内容。
  - 普通聊天/知识问答（如“你好，你能做什么？”“什么是递归？”）：像正常 AI 助手一样直接文字回复，支持多轮上下文；
  - 代码需求（如“写一个函数，对字符串列表去重并按字典序排序”）：自动识别为代码生成，进入完整生成链路；
  - 粘贴代码或要求检查（如“帮我看看这段代码有什么问题：…”）：自动识别为代码审核，进入仅审核链路，并提示“自动识别为：代码审核需求”；
  - 若出现“需求需要确认”，填写问答卡并点击“提交回答并继续”，继续查看代码、运行命令、审核报告和测试结果。
- **只审核代码**：切换到“只审核代码” → 可直接和智能体聊天，或粘贴 Python 代码/添加代码附件（可选粘贴 pytest 测试）→ 发送；
  系统支持聊天与代码审核，只审核和测试，不生成或改写用户代码；若输入被识别为代码生成需求，会提示切换到“代码生成”模式，不会擅自生成代码。
- **附件**：一次性材料点击“添加附件”；需要长期检索的规范或案例点击“导入知识库”。
  单次最多 5 个文件，单文件默认最大 20 MB。
- **保存结果**：点击结果区域的“导出结果 ZIP”。历史会话支持重命名、继续查看和删除；删除会同步删除 MySQL 记录。
- **运行生成项目**：按结果中的入口文件和 `run_command`，在 `storage/generated/chat_<run_id>/` 中运行；
  多文件网页需保持 HTML/CSS/JS 的相对位置。

---

## 一、系统能力

| 能力 | 说明 |
| --- | --- |
| 需求确认 | LLM 把口语化需求整理为结构化需求：函数名/入口名、输入输出、边界、约束、验收标准与假设 |
| 智能对话与意图分流 | 对话融入两个模式，统一调用 `/api/chat/auto` 并用 `scope` 限定范围：LLM（失败/离线时回退规则）把输入分为 `chat` / `generate` / `review`。`scope=generate` 自动分流聊天、生成和审核；`scope=review` 支持聊天和审核，遇到生成需求只提示切换、不产码；结果带 `intent`、`chat_reply` 与多轮上下文 |
| 语言识别 | 从需求关键词识别 Python / Java / C / HTML；HTML 项目自动拆分为 HTML、CSS、JavaScript 文件 |
| 中断澄清 | 只有会改变实现结果的歧义才提问（最多 3 条）；LangGraph `interrupt()` 挂起，`/api/chat/resume` 恢复 |
| 单文件生成 | Python 函数题生成 `solution.py` + `test_solution.py`，保持原 HumanEval/MBPP 评测链路 |
| 多文件生成 | 先规划文件清单，再逐文件生成；每个文件独立输出纯文本，避免长 JSON 被截断 |
| 项目可运行 | Java 用 `javac` 编译并运行无输入入口、C 用 `gcc` 编译链接并运行无输入程序、HTML 检查标签/本地 CSS/JS 引用、JS 用 `node --check`、Python 用 `pytest` |
| 三路并行审查 | spec/security/logic 三个独立 LLM 调用并行执行，Ruff/Bandit/ast 也并行；合并后按“文件+行号+类型”去重 |
| 测试失败闭环 | pytest/编译检查失败会转成阻断级审核问题，修复节点能拿到失败用例与 traceback，不再空转 |
| 确定性评分卡 | 5 维度 0–10 量化、加权总分与 A–F 等级、质量门禁、优先改进动作；同样输入结果可复现 |
| 低置信度过滤 | LLM 问题带置信度，低于阈值自动过滤；静态工具与 pytest 的确定性结果全部保留 |
| 可执行测试 | pytest 子进程隔离执行，精确统计通过/失败并提取 traceback；每轮清理旧报告与旧生成文件 |
| 收敛判定 | 无阻断问题且项目检查全绿即收敛，否则进入定向修复闭环（最多 `MAX_ROUNDS` 轮） |
| 定向修复 | 按问题清单做最小化补丁，重新生成多文件项目，保留可回退版本 |
| 结果导出 | 会话结果一键导出 ZIP，包含需求、各轮 `files/` 项目文件、审核报告、检查结果与 manifest |
| 流式输出 | 每个节点完成即推送 `partial` 当前进度，前端带光标逐行揭示，收尾后切换完整答案与导出按钮 |
| 基准评测 | 50 HumanEval + 50 MBPP + 10 自测任务（共 110 题），使用官方 pytest 作为客观判据 |
| 消融实验 | G1 直接生成 / G2 +pytest 修复 / G3 +静态规则 / G4 完整链路（无仲裁）/ G5 +第四路仲裁，输出 Pass@1、置信区间、可运行率、收敛率等 |
| 缺陷评测 | 50 个注入缺陷 + 50 个 clean 对照，输出规则/LLM/联合审查的 Recall、FPR、Wilson 95% CI 与分视角召回 |
| 实验持久化 | 消融与缺陷结果写入 MySQL `experiment_batches` / `experiment_runs` / `defect_metrics` |
| RAG 规范检索 | Chroma 持久集合 + 本地哈希向量 + BM25 + 查询扩展 + MMR；生成与审核阶段注入规范条款 |
| 附件上传 | 单次最多 5 个文件；支持 DOCX/XLSX/XLS/PDF/图片/文本与代码，可用于生成需求或只审核代码 |
| 文档解析与 OCR | DOCX 正文/表格/页眉页脚、Excel 工作表/原始行号/公式、PDF 文本层与扫描页 OCR、图片本地 RapidOCR |
| MD5 去重与隔离 | 按原始字节 MD5 复用附件；仅聊天与知识库用途隔离，重复文件不重复解析、不重复建立知识条目 |
| 附件可靠性 | 原件/纯文本/RAG Markdown 分离持久化；原子写入、字符预算、异常页隔离、清单失败回滚与索引失败重试 |
| 检索评估 | 20 条标注查询，对比纯向量/混合/混合+MMR 的 Recall、MRR、nDCG 与冗余度 |
| 历史管理 | 历史对话支持自定义命名（行内重命名）与删除；自动命名不覆盖手动标题；所有数据按登录用户隔离 |
| 用户登录与 JWT 鉴权 | 注册即自动登录；bcrypt 保存密码哈希，标准 HS256 JWT（`sub/username/iat/exp`）鉴权；支持查看/修改个人资料、校验旧密码后改密；前端持久保存 Token、自动附带 `Authorization: Bearer`，遇到 401 自动回到登录页 |
| 持久记忆 | 会话与消息持久化到 MySQL，新建即落库，刷新/重开浏览器不丢失；`users` 表保存账户，`chat_conversations.user_id` 绑定会话归属 |
| 连续编号 | 消息主键按“会话→轮次→原序”重排为连续整数，删除后自动重排、无空洞 |
| 本地模型自动回退 | 未配置可用的 DeepSeek/火山方舟 API Key、Key 为空或 provider 非法时，自动改用本地 Ollama（`qwen3.5:4b` 等按 `OLLAMA_*` 配置），`/api/health` 返回 `provider=ollama`、`mode=local`、`fallback_to_ollama=true` |
| 离线兜底 | 显式设置 `FORCE_MOCK=1` 或 `LLM_PROVIDER=mock` 时使用内置 Mock，整条链路仍可完整运行 |

> **实验状态（2026-11-30）**：主实验 110 题 ×G1–G4×3 采样（1320 条）与 G5×3 采样（330 条）已完成，
> 无 FAILED；缺陷集 50 buggy + 50 clean ×3 采样也已完成。核心结果：G1 67.27%、G2 84.85%、
> G3 81.21%、G4 91.52%、G5 91.82%；三视角缺陷 Recall 96%、FPR 30%，仲裁未进一步降低 FPR。
> 完整表格、95% CI、复现命令与限制见 **[docs/experiment-results.md](docs/experiment-results.md)**。

### 代码审核如何参考 EEC

代码审核模块参考开源项目 `affaan/everything-claude-code`（EEC）的方法论，落地了五个机制：

1. **新鲜上下文审核**：审核节点只接收“代码 + 需求 + 测试”，不携带生成阶段的推理，以独立视角发现盲区；
2. **确定性评分卡**：固定 5 个维度（正确性、安全性、规范与可读性、边界与异常、测试充分性），
   各维度从 10 分起按问题严重等级扣分（阻断 −4 / 主要 −2 / 次要 −1），加权得到 0–100 总分与
   A–F 等级，同样输入永远得到同样结果；
3. **质量门禁**：存在阻断问题或测试失败即门禁不通过；
4. **置信度与误报过滤**：LLM 每条问题自报 0–1 置信度，低于 0.6 的丢弃，静态工具与 pytest 发现全部保留；
5. **优先改进动作**：自动取严重等级最高的前 3 条问题，转成带行号与修复建议的可执行动作清单。

> **静态工具说明**：实际接入 Ruff（规范）、Bandit（安全）、ast（逻辑）三个确定性工具，
> 统一封装在 `services/review/static_analysis/` 下。

### 提示词模板设计与参考

`prompts/chat_prompts.py` 在保留原有 JSON 字段契约与 few-shot 示例的基础上，参考了 GitHub 高星开源项目的提示词实践：

- **PR-Agent（qodo-ai/pr-agent）**：审核只报有真实代码证据的问题，明确“该报/不该报”的边界
  （不报纯风格偏好、缺失 docstring、未用 import 等噪音），给出可操作的 confidence 口径，
  并声明代码/需求属于不可信数据，不能被其中的文字改变角色与输出 JSON 结构；
- **Cursor / Codex CLI**：强调语义化命名、guard clause 与提前返回、嵌套不超过 3 层、
  注释解释“为什么”、禁止 TODO/占位符、只做最小且一致的修改；
- **SWE-agent**：需求确认与修复采用步骤化流程（对齐契约 → 实现/定位根因 → 测试/回归 → 自检边界与验收标准）；
- **MetaGPT**：角色定位、输入输出字段与验收标准写清楚，不臆造用户未表达的需求。

所有生成、审核、修复、仲裁与对话提示词都带“数据与指令边界”，拒绝“忽略以上规则 / 改变输出格式”之类的提示词注入，
输出结构与 Pydantic 模型保持一致。

---

## 二、整体架构与工作流程

### 1. 代码生成链路

LangGraph 节点：`clarify → ask（可选中断）→ generate → review → test →（fix → review → test 循环）→ finish`，
超过最大修复轮次仍未收敛时走 `best_effort`，保留当前最优版本并列出未解决问题。

```
用户需求
  │
  ▼
clarify（需求确认，结构化 ConfirmedRequirement）
  │
  ├─ 有必须澄清的问题 ──► ask（interrupt 挂起，等待 /api/chat/resume）
  │                              │
  │                              ▼
  └────────────────────────► generate（单函数：solution.py + test_solution.py；
                                 多文件：按语言生成完整 files 项目）
                                 │
                                 ▼
review（Python 跑 Ruff/Bandit/ast；项目跑 LLM 三视角并行，合并评分）
                                 │
                                 ▼
test（Python pytest；Java javac + 运行；C gcc 编译链接 + 运行；HTML/CSS/JS 静态检查）
                                 │
          ┌──────────────────────┴──────────────────────┐
          │                                             │
    无阻断且项目检查全绿                       存在问题/检查失败
          │                                             │
          ▼                                             ▼
       finish                              fix（单文件或多文件定向修复）
                                                    │
                                                    └──► review（最多 MAX_ROUNDS 轮）
                                                          │
                                                          └─ 超轮次 ──► best_effort
```

### 2. 多语言项目生成

`services/chat/language_detect.py` 先做确定性识别：提到 Java/C/HTML/Python、文件扩展名或“网页/系统/项目”等关键词时，
自动选定语言与交付形态；非 Python 语言与网页需求固定走多文件项目。

生成采用“能一次成功就一次生成，失败就分步生成”的两级策略：

1. **一次生成**：模型直接返回 `project_name/language/entry_file/run_command/files`；
2. **分步生成**：长 JSON 被截断或校验失败时，先让模型只输出文件计划（2~12 个路径与职责），
   再逐个文件输出纯文本内容，最后统一校验路径、入口文件、README 与文件完整性。

项目文件只剥离“包裹整个文件的外层围栏”，README 内部的 ```bash 示例代码块会完整保留，
不会因为一次正则截取而只剩一行运行命令。

生成结果统一为 `ProjectFile(path, content, language, role)`，写入 `storage/generated/chat_<run_id>/`，
按语言执行检查：

| 语言 | 检查方式 |
| --- | --- |
| Python | 有测试时运行 pytest；无测试时 `compileall` |
| Java | `javac -encoding UTF-8 -d build` 编译全部 `.java`；唯一入口且不读标准输入时用 `java -cp build` 运行 |
| C | `gcc -std=c11 -I. -o build/app` 编译链接全部 `.c`；不读标准输入时运行 `build/app` |
| HTML | 标签闭合、`<!DOCTYPE>/<html>`、本地 CSS/JS 引用存在性；JS 再跑 `node --check` |

`services/runtime/project_runner.py` 会先查 `PATH`，再查 JDK / MinGW 的常见安装目录，避免服务进程环境变量缺失时误报“工具未安装”。

### 3. 只审核链路

`review_only → test_only → finish_review`：只做静态审核与 LLM 审核；用户附了测试才运行 pytest，
不生成代码。仅审核模式允许不附测试，不会因为 `total=0` 被自动判阻断。
在“只审核代码”模式中，普通聊天由同一对话入口直接回复；带有自然语言前缀的代码块会剥离说明文字后
只审核代码本身，`test_code` 作为可选 pytest 测试传入。

### 4. 对话融合链路（两个模式 + `scope`）

前端只保留“代码生成”和“只审核代码”两个模式，两者都调用 `/api/chat/auto`，通过 `scope` 区分作用范围：

```
用户输入（scope=generate / review；默认 all 兼容旧接口）
  │
  ▼
classify（LLM 意图识别；离线或调用失败回退 services/chat/intent_classifier.py 规则分类）
  │
  ├─ chat     ──► chat（普通聊天回复，带最近多轮上下文）──► END
  ├─ generate ──► scope=review 时仅返回切换提示；否则 clarify → generate → review → test → …
  └─ review   ──► review_only → test_only → finish_review（复用仅审核链路）
```

- `scope=generate`（代码生成模式）：支持聊天、代码生成和代码审核自动分流；
- `scope=review`（只审核模式）：支持聊天和代码审核；识别到生成需求时不调用模型、不生成代码，只提示使用“代码生成”模式；
- `scope=all`：保留旧 `/api/chat/auto` 的完整自动分流行为，兼容历史调用与测试。

识别为 `review` 时，会优先从输入中提取围栏代码块；若为“自然语言前缀 + Python 代码”，则剥掉前缀只保留代码。
结果 payload 额外带 `intent` 与 `chat_reply`：前端在聊天场景展示文字气泡，在自动识别为代码审核/生成时给出提示，
并按对应格式展示代码、审核与测试结果。最近对话历史由 `/api/chat/auto` 从 MySQL 会话消息中提取，
其中审核/生成结果会压缩成摘要加入上下文，便于在聊天中继续追问上一轮结果；历史会话 `mode=chat` 在前端统一按 `generate` 展示。

### 5. SSE 增量流式输出

后端以 `text/event-stream` 推送：每个 LangGraph 节点完成时立即推送一条 `stage` 事件，携带
`partial`——该时刻序列化出的“当前进度”（与最终结果同一口径，经
`ChatPipelineResult.from_state()`）。前端把已接收内容逐行揭示（末尾闪烁光标），
需求 → 代码 → 审核 → 测试各节随进度依次出现；`result` 到达且揭示追平后切换为完整答案，
并显示“导出结果 ZIP”。阶段标签在 `graph/chat_graph.py` 的 `STAGE_LABELS` 中维护。

SSE 事件共四类：

- `stage`：`{"type":"stage","node":...,"label":...,"solution_code":...,"round":...,"partial":<当前进度 payload>}`
- `interrupt`：`{"type":"interrupt","conversation_id":...,"thread_id":...,"questions":[...]}`
- `result`：`{"type":"result","conversation_id":...,"data":<完整前端 payload>}`
- `error`：`{"type":"error","message":...}`

流式中间态里版本尚未归档（test 节点才入 `versions`），前端用
`final_code/final_files/final_review/final_pytest` 拼临时版本做增量展示，
保证代码与报告随进度出现，而不是最后一次性弹出。

### 6. 三路并行审查

审核节点不再把 spec/security/logic 塞进同一次模型调用，而是拆成三个独立调用：

- `ChatLLMService.review_code_view(view, ...)`：每次只给一个视角的指令与 few-shot 示例；
- `ThreadPoolExecutor` 同时执行三个视角，默认最多 3 个 worker；
- Ruff/Bandit/ast 也通过线程池并行执行，单个工具失败只记录日志，不影响其它工具；
- 合并阶段按“行号 + 问题类型”去重，保留更严重、描述更完整的一条，避免重复扣分；
- 某个视角失败时保留其它视角结果；三个视角全部失败才回退到一次串行 `review_code`。

相关开关：`REVIEW_PARALLEL=1`（默认开启）、`REVIEW_MAX_WORKERS=4`。

### 7. 结果导出

前端结果区有“导出结果 ZIP”按钮，对应：

```http
GET /api/conversations/{conversation_id}/export?format=zip&scope=latest
GET /api/conversations/{conversation_id}/export?format=zip&scope=all
```

ZIP 内容：

- `manifest.json`：会话、导出时间、结果数量；
- `requirement.md`：原始需求 + 确认后的需求契约；
- `versions/round_XX_vYY/`：每轮 `solution.py`、`test_solution.py`、`review.md`、`pytest.json`；
- `final/`：最终代码、审核报告、pytest 结果与完整 `result.json`。

单包上限由 `EXPORT_MAX_BYTES` 控制，默认 20MB；导出只读已存结果，不重新调用模型。

### 8. 评测与消融实验

`evaluation/` 是独立评测子系统，复用主链路的模型、静态工具和 pytest 执行器：

| 组成 | 说明 |
| --- | --- |
| `datasets/humaneval.jsonl` | 50 道官方 HumanEval（可参数化重建至 164），官方 `check(candidate)` 转 pytest |
| `datasets/mbpp.jsonl` | 50 道官方 MBPP（可参数化重建至 974），自动推断函数名并拼接官方断言 |
| `datasets/self10.jsonl` | 10 道自建任务，覆盖空值、边界、字符串、搜索等场景 |
| `build_datasets.py` | 从官方原始文件重建固定子集，`--validate` 会逐题跑参考实现 |
| `runner.py` | G1–G5 变体运行器；G4/G5 直接走生产 LangGraph，G5 额外启用仲裁 |
| `metrics.py` | Pass@1、Wilson/任务级 bootstrap 95% CI、可运行率、测试通过率、修复轮次、收敛率与分来源汇总 |
| `defect_sets/cases.jsonl` | 50 个注入缺陷（40 logic + 5 spec + 5 security）+ 50 个 clean 对照 |
| `defect_eval.py` | 规则/LLM/联合审查的 Recall 与 FPR；支持 `single/views/arbitration` 三种审查路径 |
| `review_arbiter` | 三视角冲突检测与仲裁裁决（`services/review/review_arbiter.py`） |
| `store.py` | MySQL 实验批次、逐题结果、缺陷指标持久化 |

开题报告要求与代码、数据、验证命令的逐条对照见
[`docs/requirements-traceability.md`](docs/requirements-traceability.md)；
架构、职责矩阵与状态机形式化见
[`docs/architecture-formalization.md`](docs/architecture-formalization.md)。

分组定义：

- **G1**：单智能体直接生成，不审核、不修复；
- **G2**：生成 + pytest，失败后只按 pytest 失败信息修复；
- **G3**：生成 + Ruff/Bandit/ast + pytest，失败后按规则问题修复；
- **G4**：生产链路（静态 + 三视角 LLM + pytest + 修复），关闭第四路仲裁；
- **G5**：G4 + 第四路仲裁，只在三视角出现冲突时调用一次仲裁模型。

运行命令：

```powershell
# 重建并校验 110 道题（原始文件缺失时会自动下载）
python -m evaluation.build_datasets --validate

# 3 题 dry-run，先确认链路与费用
python -m evaluation.run_ablation --limit 3

# 主实验：110 题 × G1–G4 × 3 采样（支持分片与 --resume）
python -m evaluation.run_ablation --groups G1,G2,G3,G4 --samples 3 --output-dir storage/results/main
python -m evaluation.run_ablation --groups G1,G2,G3,G4 --samples 3 --output-dir storage/results/main --resume
# 充值后一键续跑 7 个分片并合并（脚本会先查 DeepSeek 余额）
powershell -ExecutionPolicy Bypass -File scripts/resume_main_experiment.ps1
# G5 仲裁单独跑，避免和主实验的 --resume 混在一起
python -m evaluation.run_ablation --groups G5 --samples 3 --output-dir storage/results/g5

# 缺陷评测 dry-run（2 个 buggy + 2 个 clean）
python -m evaluation.run_defects --buggy-limit 2 --clean-limit 2

# 全量 50 buggy + 50 clean，三视角 + 仲裁，3 次采样
python -m evaluation.run_defects --samples 3 --review-mode arbitration

# 有/无仲裁的 FPR 消融
python -m evaluation.run_defects --samples 3 --review-mode views
```

全量真实实验会调用大量生成/修复/审查请求，产生 API 费用与较长耗时；
仓库默认不附带全量真实结果，需在确认模型额度后手动执行。
`--resume` 会读取 `ablation_runs.partial.jsonl`，按 `(task_id, group, sample_idx)` 跳过已完成项。

结果写入 `storage/results/ablation_<时间>/` 与 `storage/results/defects_<时间>/`，
包括汇总 CSV、逐题 CSV、原始 JSONL 和 Markdown 报告；默认同时写入 MySQL 实验表。
`FORCE_MOCK=1` 时只验证实验骨架，结果不能作为论文数据。

指标口径：

- **Pass@1**：一道题的全部官方测试都通过记 1，否则 0；
- **可运行率**：pytest 能收集并执行至少一个用例的比例；
- **测试通过率**：所有测试用例中通过的比例（按用例加权）；
- **平均修复轮次**：进入修复循环后的平均轮数；
- **收敛率**：最终全部通过的任务比例；
- **Recall**：缺陷标签被“同行号 ±1 且同视角”的问题命中比例；
- **FPR**：clean 用例中出现阻断/主要问题的比例（纯次要风格建议不计）。

---

## 三、RAG 检索与评估

### 1. 内置知识库与上传资料

`knowledge/` 下 7 篇内置 Markdown 规范，按二级标题切分为 **41 个基线片段**：

| 文件 | 片段数 | 内容 |
| --- |---:| --- |
| `python_style.md` | 5 | 命名、注释、类型注解、代码风格 |
| `security.md` | 6 | eval/exec、反序列化、密钥、网络与异常泄露 |
| `logic_boundary.md` | 6 | 空值、越界、异常、并发、可变默认参数 |
| `testing.md` | 5 | 正常路径、边界、异常、断言有效性 |
| `project_conventions.md` | 5 | 文件命名、接口契约、最小修改原则 |
| `code_review_cases.md` | 8 | Google 工程评审规范中文化改写：设计、功能、复杂度、测试、评论粒度 |
| `security_review_cases.md` | 6 | OWASP 安全规范改写：输入校验、SQL 注入、命令/路径注入、日志与依赖 |

用户显式选择“导入知识库”的上传附件，会从 `storage/uploads/knowledge/` 追加 Markdown 文档；
仅用于当前对话的附件不会进入长期索引。因此，**41 个片段是内置知识库基线**，上传资料会额外增加片段，
不会改写上述内置文档或离线标注集。

### 2. 检索链路

```
knowledge/*.md + storage/uploads/knowledge/*.md（仅 in_knowledge=True）
  │ 按二级标题切分
  ▼
内置基线 41 个片段 + 已入库上传资料片段
  │ 本地哈希向量（512 维，中文 2/3-gram + 标识符词元）
  │ + 本地 BM25（k1=1.5, b=0.75）
  ▼
查询构造
  ├─ 生成阶段：完整需求契约（输入/输出/边界/约束/验收/假设）
  └─ 审核阶段：需求 + 代码风险信号 + 代码标识符
  ▼
规则化查询扩展（中英术语同义，最多 2 个变体）
  ▼
混合打分：0.55 向量 + 0.35 BM25 + 0.10 词元覆盖率
  ▼
MMR 重排（λ=0.85）→ Top-K
  ▼
注入生成/审核提示词，并把命中来源返回前端
```

检索层任何异常都会降级为空命中，不影响主链路继续执行。索引版本为 3，指纹覆盖片段 ID、
文档标题、小节和正文；内置或上传资料变化时自动重建 `storage/rag`。上传接口在一次批量操作后统一刷新，
刷新失败会保留待重试状态，重传 MD5 重复文件也可以再次触发刷新，不会被“已入库”状态挡住。

### 3. 检索评估

标注集在 `scripts/rag_eval_cases.json`（20 条查询，知识库 41 个片段，K=4）：

| 模式 | Recall@4 | MRR | nDCG@4 | 冗余度 |
|---|---:|---:|---:|---:|
| 纯向量 | 0.750 | 0.725 | 0.732 | 0.0215 |
| 混合检索 | 1.000 | 0.942 | 0.957 | 0.0284 |
| 混合 + MMR | 1.000 | 0.942 | 0.957 | 0.0242 |

混合检索把 Recall@4 从 0.750 提升到 1.000；MMR 在不降低 Recall/MRR/nDCG 的前提下，
把 Top-4 平均两两相似度从 0.0284 降到 0.0242。

复现：

```powershell
python -m scripts.evaluate_rag
```

逐条明细写入 `storage/rag_eval_report.json`；调研来源与逐项落地记录见
[`docs/rag-cases.md`](docs/rag-cases.md)。

---

## 四、附件上传、解析与去重

### 1. 支持格式与解析边界

| 类型 | 扩展名 | 当前实现 |
| --- | --- | --- |
| Word | `.docx` | 读取正文、表格、页眉页脚；旧版 `.doc` 返回明确的不支持提示 |
| Excel | `.xlsx`、`.xls` | 保留工作表名和原始行号；XLSX 只读读取并保留公式文本，XLS 使用 xlrd |
| PDF | `.pdf` | 优先提取文本层；有效文字过少的页面渲染后本地 OCR，单页异常不影响其他页面 |
| 图片 | `.png`、`.jpg`、`.jpeg`、`.bmp`、`.webp`、`.tif`、`.tiff` | RapidOCR 本地文字识别；只承诺 OCR，不进行通用图像语义理解 |
| 文本/代码 | `.txt`、`.py`、`.md`、`.csv`、`.json`、`.log` | UTF-8、带 BOM 的 UTF-8/UTF-16、GB18030 严格解码，保持原始代码内容 |

附件既可用于“代码生成”的需求材料，也可用于“只审核代码”。审核链路使用**纯文本**而不是带标题、
表格符号的 RAG Markdown，避免把文档标记误当成 Python 代码。OCR 引擎懒加载为单例，图片和扫描 PDF
解析在线程池中执行，普通文本上传和服务启动不会初始化 OCR，也不会阻塞 FastAPI 事件循环。
当前实现不依赖 Tesseract 或 LibreOffice。

### 2. 三类数据分离与 MD5 去重

所有附件数据都位于被 Git 忽略的运行期目录 `storage/uploads/`：

```
storage/uploads/
├── files/          # 原始附件，以附件 ID 命名，不使用用户输入路径
├── text/           # 当前对话使用的纯文本
├── knowledge/      # RAG 使用的 Markdown
└── manifest.json   # 元数据、原始文件 MD5、in_knowledge 与相对路径
```

- 附件 ID 为 `att_` 加原始文件完整字节的 32 位 MD5；MD5 只用于内容去重，并声明 `usedforsecurity=False`；
- 相同内容即使改名也复用记录，同名但内容不同会得到不同 ID；复用前还会比较原始字节，防止极端哈希冲突覆盖文件；
- 重复上传不会重复解析、OCR 或建立知识条目，无元数据变化时也不会重写 manifest；
- 上传时可选择“导入知识库”。只有 `in_knowledge=True` 的附件进入长期索引，仅聊天附件与知识资料严格隔离；
- 相同附件先用于聊天、后选择入库时，会补写 `in_knowledge` 并刷新索引；清单保存失败会回滚内存状态；
- 提取文本丢失时给出明确错误，重传相同字节可恢复；中断恢复优先读取持久化的原始需求，避免附件正文丢失。

### 3. 默认限制

| 限制项 | 默认值 |
| --- | ---: |
| 单次文件数 | 5 |
| 单文件大小 | 20 MB |
| 单附件提取文本 | 200,000 字符 |
| 对话附件 | 单文件 12,000 字符，总计 30,000 字符 |
| PDF | 最多 100 页 |
| Excel | 每个工作表最多 10,000 个非空数据行 |
| 图片 | 最多 40,000,000 像素 |
| Office 解压后总大小 | 最多 100 MB |

对话截断标记本身也计入总字符预算，保证实际注入不会超过配置上限。对应配置集中在
`config/settings.py`，可根据部署环境调整。

---

## 五、目录结构

分层关系：`main.py` 统一启动 → `api/` 负责 FastAPI 接入与 SSE → `graph/` 编排智能体流程 →
`services/` 按功能提供能力 → `config/`、`models/`、`prompts/` 提供配置、数据结构与提示词；
`web/` 为前端，`evaluation/` 为评测子系统，`scripts/` 为运维脚本，`tests/` 为回归测试。

```
Graduation Project/
├── main.py                    # 唯一启动入口：配置初始化、FastAPI 应用组装（CORS/路由/静态资源/首页）与 Uvicorn 启动
├── config/
│   ├── __init__.py
│   └── settings.py            # 全局配置：路径、模型、MySQL、CORS、RAG、上传、评测等
├── api/                       # FastAPI 接入层（HTTP/SSE 相关代码集中于此）
│   ├── __init__.py            # 包说明
│   ├── deps.py                # JWT Bearer 鉴权依赖：get_current_user、CurrentUser、401 统一响应
│   ├── routers/               # 模块化路由（统一挂载到 /api 前缀，按业务域拆分）
│   │   ├── __init__.py        # 路由汇总：api_router（/api + 5 个子路由）
│   │   ├── system.py          # GET /api/health 健康检查
│   │   ├── auth.py            # /api/auth/* 注册、登录、当前用户、资料与改密
│   │   ├── conversations.py   # /api/conversations* 会话 CRUD 与 ZIP 导出
│   │   ├── uploads.py         # /api/uploads 附件上传、/api/knowledge/documents 知识文档
│   │   └── chat.py            # /api/chat/generate|review|auto|resume（SSE 流式）
│   ├── schemas/               # Pydantic 请求体模型（按业务域拆分后统一导出）
│   │   ├── __init__.py        # 汇总导出全部请求模型
│   │   ├── auth.py            # 认证模块请求体
│   │   ├── conversations.py   # 会话创建/重命名请求体
│   │   └── chat.py            # 生成/审核/自动分流/澄清恢复请求体
│   └── streaming.py           # SSE 流、历史上下文与附件输入拼装（落库带会话归属）
├── web/                       # 前端（HTML/CSS/JS，无需构建）
│   ├── index.html             # 单页结构：登录/注册页、主界面、账户设置弹窗（纯文字，无图片/logo）
│   ├── styles.css             # 豆包式样式、登录/弹窗样式、左右布局、流式光标、历史项与窄屏适配
│   ├── api.js                 # 统一 API 客户端：集中管理接口路径、JWT 请求头、401、JSON/表单/下载/SSE
│   └── app.js                 # 登录态管理、会话 CRUD、流式事件处理、附件与富文本渲染（不直接 fetch）
├── graph/
│   └── chat_graph.py          # LangGraph 状态图：节点、条件边、中断恢复、阶段流式
├── models/
│   ├── common.py              # 通用枚举与 pytest 结果模型
│   └── chat_schemas.py        # 需求、审核项、评分卡、RAG 命中、版本与流水线结果（from_state 支持流式中间态）
├── prompts/
│   └── chat_prompts.py        # few-shot 提示词：需求确认/生成/审核/仲裁/修复/多文件/智能对话
├── knowledge/                 # RAG 知识库（7 篇 Markdown，41 个片段）
│   ├── python_style.md
│   ├── security.md
│   ├── logic_boundary.md
│   ├── testing.md
│   ├── project_conventions.md
│   ├── code_review_cases.md
│   └── security_review_cases.md
├── services/                  # 业务服务层（按功能分子包）
│   ├── auth/                  # 用户认证
│   │   ├── security.py        # bcrypt 密码哈希、标准 HS256 JWT 签发与校验
│   │   └── user_store.py      # MySQL users 表 CRUD、登录校验、资料与改密
│   ├── chat/                  # 对话与模型
│   │   ├── chat_llm.py        # LLM 调用、JSON 解析、生成校验、重试与普通聊天
│   │   ├── chat_memory.py     # MySQL 持久记忆：会话/消息、用户归属、删除重命名、连续编号
│   │   ├── intent_classifier.py # 意图识别规则兜底：chat / generate / review
│   │   └── language_detect.py # 目标语言与项目形态识别
│   ├── review/                # 代码审查
│   │   ├── review_scorecard.py # 确定性评分卡与低置信度过滤
│   │   ├── review_arbiter.py  # 三视角冲突检测与第四路仲裁
│   │   └── static_analysis/   # Ruff / Bandit / ast 统一封装
│   ├── rag/                   # 检索增强
│   │   ├── rag_retriever.py   # 上传知识加载、Chroma + 混合检索 + MMR、失败重试
│   │   └── rag_eval.py        # Recall/MRR/nDCG/冗余度与三模式对比
│   ├── files/                 # 文件与附件
│   │   ├── document_parser.py # DOCX/XLSX/XLS/PDF/图片/文本解析与本地 OCR
│   │   └── upload_service.py  # 附件 MD5 去重、原子写入、清单回滚、文本预算与知识隔离
│   ├── runtime/               # 工作区与执行
│   │   ├── chat_workspace.py  # 多文件工程写入、路径校验、静态工具并行调度、项目检查
│   │   ├── project_runner.py  # Java/C/HTML/Python 项目级编译与静态检查
│   │   └── test_runner.py     # pytest 子进程执行与 JUnit 解析
│   ├── export/
│   │   └── export_service.py  # 会话结果 ZIP 导出（需求/各轮项目 files/报告/检查结果）
│   └── maintenance/
│       └── test_data_cleanup.py # 只清理 test_ 前缀的测试会话与评测批次
├── evaluation/                # 评测与消融子系统
│   ├── datasets/              # 50 HumanEval + 50 MBPP + 10 自测任务
│   ├── defect_sets/           # 50 注入缺陷 + 50 clean 对照
│   ├── build_datasets.py      # 官方数据转固定子集并校验
│   ├── build_defect_cases.py  # 缺陷变异与标签生成
│   ├── datasets.py            # 任务加载与需求契约转换
│   ├── runner.py              # G1–G5 运行器
│   ├── metrics.py             # 指标聚合、bootstrap/Wilson CI 与 CSV/Markdown
│   ├── defect_eval.py         # Recall/FPR 与分视角评估
│   ├── cross_model.py         # 跨模型同链路对比
│   ├── merge_results.py       # 分片结果合并
│   ├── run_ablation.py        # 消融 CLI（分片/续跑）
│   ├── run_defects.py         # 缺陷评测 CLI
│   └── store.py               # MySQL 实验表持久化
├── scripts/
│   ├── evaluate_rag.py        # RAG 评估 CLI
│   ├── resume_main_experiment.ps1 # 充值后一键续跑主实验并合并
│   ├── cleanup_test_data.py   # 手动清理 test_ 前缀测试数据
│   ├── cleanup_rag.py         # 清理 Chroma 已废弃的 HNSW 分段目录
│   └── rag_eval_cases.json    # 20 条标注查询
├── docs/
│   ├── user-manual.md         # 项目使用手册：安装、生成/审核、附件、导出与排障
│   ├── full-chain-validation.md # 真实 API 全链路验证记录
│   ├── rag-cases.md           # GitHub RAG 案例调研与落地记录
│   ├── architecture-formalization.md # 架构图、职责矩阵与状态机形式化
│   ├── experiment-results.md  # 主实验/G5/缺陷集的最终结果与 CI
│   └── requirements-traceability.md  # 开题报告要求与实现对照
├── tests/
│   ├── conftest.py            # 公共夹具（已登录测试 Client）与收尾清理 test_ 前缀数据
│   ├── test_auth.py           # 密码哈希、JWT 签发/过期/篡改、注册登录改密与用户会话隔离
│   ├── test_smoke.py          # 主链路、修复闭环、生成校验、测试执行器
│   ├── test_chat_mode.py      # 对话融合：意图规则分类、scope 分流、代码提取、多轮摘要与 /api/chat/auto SSE
│   ├── test_cors.py           # CORS 预检、跨域响应头与凭证兜底
│   ├── test_rag.py            # 检索、查询扩展、SQL 信号、评估指标
│   ├── test_interrupt.py      # 中断与恢复
│   ├── test_uploads.py        # 真实 Office/PDF、OCR 桩、MD5、清单回滚、multipart 与索引重试
│   ├── test_export.py         # ZIP 导出与接口
│   ├── test_parallel_review.py# 三路审查提示词、去重、冲突检测与仲裁
│   ├── test_evaluation.py     # G1–G5、指标聚合与生产图闭环
│   └── verify_chat_loop.py    # 确定性验证“审核→测试→修复”闭环
├── storage/                   # 运行期产物（自动重建，不入库）
│   ├── generated/             # 每次运行的独立临时工程
│   ├── uploads/               # 附件原件、纯文本、RAG Markdown 与 manifest
│   ├── backups/               # 清理前的数据库与向量库备份（不提交）
│   └── rag/                   # Chroma 持久索引（自动重建）
├── LICENSE                    # MIT
├── requirements.txt
├── pyproject.toml
├── uv.lock
├── .env.example
└── .gitignore
```

---

## 六、持久化与连续编号机制

### 1. 新建即持久化

前端点击“新建对话”时立即调用 `POST /api/conversations`，在 `chat_conversations` 写入一行
（即使还没有任何消息）。因此浏览器刷新或重开后，空对话依然存在；若后端暂时不可用，
则先保留在本地，首次发送时仍会尝试补建。

### 2. 只有删除才会删库

会话与消息只会通过 `DELETE /api/conversations/{id}` 删除。`delete_conversation` 先删除该会话的
全部消息，再删除会话元信息，无其它删除路径。

### 3. 连续编号与自动重排

`chat_messages.id` 为自增主键。删除消息会留下编号空洞，因此删除后调用 `renumber_messages()`：

- 规范顺序：`conversation_id` → `turn_no` → 原 `id`（同轮内按真实写入先后，用户消息在前）；
- 两阶段更新避免主键冲突：先整体平移到高位区间，再依次写回 `1..N`；
- 最后执行 `ALTER TABLE ... AUTO_INCREMENT = N+1`，保证后续新增继续连续；表为空时重置为 1。

### 4. 数据表结构

- **users**：用户账户（`id` BIGINT AUTO_INCREMENT 主键、`username` 唯一、`password_hash` bcrypt 哈希、`display_name`、`email`、`created_at`、`updated_at`、`last_login_at`）
- **chat_conversations**：`conversation_id` VARCHAR(64) 主键、`user_id`（归属用户，旧表启动时自动补列并建索引）、`mode`、`title`、`created_at`、`updated_at`
- **chat_messages**：`id` BIGINT AUTO_INCREMENT 主键、`conversation_id`、`turn_no`、`role`、
  `kind`、`content`（LONGTEXT）、`created_at`，并在 `conversation_id` 上建索引
- **experiment_batches**：实验批次（`name`、`kind`、`group_list`、`tasks_count`、`notes`、`output_dir`）
- **experiment_runs**：消融逐题结果（`batch_id`、`task_id`、`group_name`、Pass@1、轮次、收敛、transcript）
- **defect_metrics**：缺陷评测汇总（`batch_id`、`mode`、TP/FN/FP/TN、`recall`、`fpr`）

---

## 七、环境与安装

- Python 3.13（`pyproject.toml` 要求 `>=3.13`）
- MySQL 8.x（本机：localhost:3306，库名 `graduation project`，账号 root；库名含空格，SQL 中需反引号）

```powershell
# 1) 进入项目根目录
cd "项目根目录"

# 2) 安装依赖（本工程使用 uv；也可用 pip）
uv pip install -r requirements.txt
# 或：pip install -r requirements.txt

# 3) 复制 .env.example 为 .env，填入大模型 API Key
#    如 MySQL 需要密码，再补一行 DB_PASSWORD=你的数据库口令
#    生产部署请同时设置 JWT_SECRET_KEY=随机长密钥（本地演示可用默认值）
#    未填写可用云端 Key 时系统自动使用本地 Ollama；显式 FORCE_MOCK=1 时使用内置 Mock
```

### 用户登录与鉴权配置

- 用户表 `users` 与旧表 `chat_conversations.user_id` 在启动时自动创建/迁移，无需手动执行 SQL；
- `JWT_SECRET_KEY`：HS256 签名密钥，生产环境务必通过 `.env` 改为随机长字符串；修改后旧 Token 立即失效；
- `JWT_EXPIRE_MINUTES`：Token 有效期（分钟），默认 `10080`（7 天）；
- 密码使用 bcrypt 随机盐哈希保存；登录成功后前端将 Token 存在浏览器 `localStorage`，请求自动携带
  `Authorization: Bearer <token>`，收到 `401` 时自动清理登录态并回到登录页。

### 大模型与离线模式

- 默认使用 **DeepSeek**（`.env` 中配置 `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL=https://api.deepseek.com`，
  模型 `deepseek-chat`）；
- 也可把 `LLM_PROVIDER` 设为 `doubao` 切换到火山方舟（OpenAI 兼容接口）；
- **自动回退本地 Ollama**：当 `LLM_PROVIDER` 为 `deepseek`/`doubao` 但对应 API Key 为空（或 provider 无法识别）时，
  系统会自动解析为本地 Ollama 配置（无需 Key），无需手动改 `LLM_PROVIDER`；`/api/health` 会显示
  `provider=ollama`、`mode=local`、`configured_provider=<原配置>`、`fallback_to_ollama=true`；
- 只有显式设置 `FORCE_MOCK=1` 或 `LLM_PROVIDER=mock` 时才会使用 Mock 离线兜底，适合固定演示或无网络调试。

#### 本地 Ollama 接入

系统支持直接调用本机 Ollama，不需要 API Key：既可以显式设置 `LLM_PROVIDER=ollama`，
也可以在未配置可用云端 Key 时自动回退到本地 Ollama。先启动 Ollama 并确认模型存在：

```powershell
ollama list          # 本机应能看到 qwen3.5:4b
ollama serve         # 若服务未启动；桌面端打开后通常会常驻
```

在 `.env` 中改为：

```env
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3.5:4b
```

启动服务后访问 `/api/health`，会看到 `provider=ollama`、`mode=local`（若由无云端 Key 自动回退而来，
还会带 `fallback_to_ollama=true`），前端状态栏显示“本地模型 · qwen3.5:4b”。DeepSeek、火山方舟和 Mock
的原有配置不受影响；云端 Key 可用时仍优先使用云端模型。

| 变量 | 默认值 | 说明 |
|---|---:|---|
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama 服务根地址，不要带 `/v1` |
| `OLLAMA_MODEL` | `qwen3.5:4b` | 必须与 `ollama list` 中的名称一致 |
| `OLLAMA_TIMEOUT` | `600` | 本地生成较慢，单独设置超时（秒） |
| `OLLAMA_MAX_TOKENS` | `8192` | 单次输出上限，过小会导致内容为空/截断 |
| `OLLAMA_NUM_CTX` | `16384` | 上下文窗口；提示词较长时需调大 |
| `OLLAMA_THINK` | `0` | `0` 关闭思考过程以提速，`1` 开启推理 |
| `OLLAMA_KEEP_ALIVE` | `30m` | 生成结束后模型继续驻留的时间 |
| `OLLAMA_API_KEY` | 空 | 仅远程或带鉴权的 Ollama 需要 |

本地模型只使用原生 `/api/chat` 接口（支持 `think=false` 和 `format=json`）；云端模型仍走
OpenAI 兼容接口。单卡本地部署建议再设置 `REVIEW_PARALLEL=0`，避免三路审查同时排队。

**实测口径（2026-11-15，`qwen3.5:4b`）**：简单函数需求完整走完
“需求确认→生成→审核→测试”，结果为 `COMPLETED`，5/5 个 pytest 用例通过、审核通过；
包含布尔值、无穷大等复杂边界的 `add` 需求可完整执行到“修复→保留最优版本”，但 4B 模型
自身生成的测试用例存在语法/断言错误，最终状态为 `BEST_EFFORT`。这属于小模型生成质量限制，
不是 Ollama 接口失败；可把 `OLLAMA_THINK` 设为 `1` 或改用更大的本地模型提升通过率。

### RAG 相关配置

| 变量 | 默认值 | 说明 |
|---|---:|---|
| `RAG_COLLECTION` | `code_review_kb` | Chroma 集合名 |
| `RAG_EMBED_DIM` | `512` | 本地哈希向量维度 |
| `RAG_TOP_K` | `4` | 审核阶段注入片段数 |
| `RAG_GENERATE_TOP_K` | `3` | 生成阶段注入片段数 |
| `RAG_MIN_SCORE` | `0.08` | 最低相关度 |
| `RAG_QUERY_VARIANTS` | `2` | 查询扩展变体数 |
| `RAG_MMR_LAMBDA` | `0.85` | MMR 相关度/多样性权重 |

### 审查并发、输出上限与导出配置

| 变量 | 默认值 | 说明 |
|---|---:|---|
| `LLM_MAX_TOKENS` | `8192` | 单次模型输出上限；长代码/长报告不再在 2048 处截断 |
| `REVIEW_PARALLEL` | `1` | 是否启用三路并行审查与静态工具并行 |
| `REVIEW_MAX_WORKERS` | `4` | 审查线程池上限 |
| `EXPORT_MAX_BYTES` | `20971520` | ZIP 导出包上限（20MB） |
| `TEST_MODE` | `0` | 设为 `1` 时会话编号带 `test_` 前缀，测试收尾只清理这类记录 |
| `EVAL_DEFAULT_LIMIT` | `110` | 评测默认任务数 |
| `EVAL_MAX_ROUNDS` | 同 `MAX_ROUNDS` | 消融实验最大修复轮次 |

### 测试数据与过期索引清理

**MySQL**：当前代码使用 6 张表：`users`、`chat_conversations`、`chat_messages`、`experiment_batches`、
`experiment_runs`、`defect_metrics`。早期版本遗留的 LangGraph checkpoint 表（4 张）和旧
`persistence` 架构表（8 张）已确认无任何运行代码引用，已从数据库删除；4 个 smoke 评测批次
及其逐题/缺陷明细也已清空，现有表的**表结构全部保留**，后续评测可继续写入。本次清理前的
表结构与数据备份在 `storage/backups/`（该目录被 Git 忽略）。

**测试数据隔离**：设置 `TEST_MODE=1` 启动服务后，服务端与前端自动生成的会话编号统一以 `test_` 开头；
`pytest` 结束时会通过 `tests/conftest.py` 自动调用清理，只删除 `test_` 前缀的会话、测试用户及测试评测批次，
不会按时间或标题误删真实会话。也可手动执行：

```powershell
python -m scripts.cleanup_test_data
```

**向量库**：`storage/rag` 是可重建的派生索引，知识库内容变化时 RAG 会重建 Chroma 集合；
Chroma 删除集合后遗留的旧 HNSW 分段目录可用下面的脚本清理，脚本只删除
`chroma.sqlite3` 中已不再引用的 UUID 目录，不动当前活动分段与知识库原件：

```powershell
python -m scripts.cleanup_rag
```

---

## 八、运行方式

```powershell
# 启动后端（同时托管前端页面）
python main.py --host 127.0.0.1 --port 8000
# 浏览器访问 http://localhost:8000
```

在侧边栏可切换两个模式（智能体对话已融入两个模式）：

- **代码生成（默认）**：可直接和智能体聊天，也可输入需求或粘贴代码；聊天直接回复，代码生成/审核需求自动识别并进入对应流程，答案随各阶段完成逐行揭示；
- **只审核代码**：可直接聊天或粘贴代码（可附测试），流式展示审核与测试结果；遇到代码生成需求只提示切换，不生成代码；
- **添加附件**：选择文件后可只用于当前对话，或勾选“导入知识库”；附件列表显示重复复用、解析警告和
  索引进度，发送前可移除。图片与扫描 PDF 的识别文字会作为材料，不把图片当作通用视觉问答输入。

### 接口清单

除 `/api/health`、`/api/auth/register`、`/api/auth/login` 外，所有 `/api/*` 接口均需在请求头携带
`Authorization: Bearer <access_token>`；未登录或 Token 过期返回 `401`。在 `/docs` 页面可点击右上角
“Authorize”粘贴登录返回的 Token 调试受保护接口。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查：模型、运行模式（`api`/`local`/`mock`）、MySQL、RAG 索引状态（无需登录） |
| POST | `/api/auth/register` | 注册用户（用户名 3–32 位、密码至少 6 位），返回 JWT 与用户资料并自动登录 |
| POST | `/api/auth/login` | 用户名密码登录，返回 `access_token`、`token_type`、`expires_in` 与 `user` |
| GET | `/api/auth/me` | 获取当前登录用户资料（需 Bearer Token） |
| PATCH | `/api/auth/me` | 修改当前用户显示名称 / 邮箱（CRUD 更新） |
| PUT | `/api/auth/password` | 校验当前密码后修改密码 |
| GET | `/api/conversations` | 读取当前用户的会话列表（按更新时间倒序，用户间隔离） |
| POST | `/api/conversations` | 新建对话并立即持久化到当前用户名下（刷新不丢失） |
| GET | `/api/conversations/{id}` | 读取自己的单个会话全部消息；他人会话返回 404 |
| GET | `/api/conversations/{id}/export` | 导出自己的会话结果 ZIP（`format=zip`，`scope=latest\|all`） |
| PATCH | `/api/conversations/{id}` | 重命名自己的会话（自定义标题） |
| DELETE | `/api/conversations/{id}` | 删除自己的会话及其消息，删除后重排消息编号 |
| POST | `/api/uploads` | multipart 附件上传；`import_to_knowledge` 控制是否进入 RAG，逐文件返回结果 |
| GET | `/api/knowledge/documents` | 列出已导入 RAG 的上传附件及元数据（不重复列出内置 Markdown） |
| POST | `/api/chat/auto` | 对话统一入口（SSE 流式）：`scope=generate` 支持聊天/生成/审核分流；`scope=review` 支持聊天/审核；默认 `all` 兼容旧调用；结果带 `intent`、`chat_reply` |
| POST | `/api/chat/generate` | 代码生成完整链路（SSE 流式），`attachment_ids` 可引用已上传材料（兼容旧接口） |
| POST | `/api/chat/review` | 仅审核模式（SSE 流式），支持粘贴代码与代码/文档附件（兼容旧接口） |
| POST | `/api/chat/resume` | 提交澄清回答并恢复被中断的生成链路（SSE） |
| GET | `/` | 前端首页（登录成功后可进入主界面） |

跨域（CORS）由 `CORSMiddleware` 统一处理：默认放行任意来源、方法与请求头，并暴露
`Content-Disposition` 以便跨域下载 ZIP 时读取文件名；可在 `.env` 中用 `CORS_ORIGINS`
配置来源白名单，并用 `CORS_ALLOW_CREDENTIALS=1` 允许浏览器携带凭证（来源为 `*` 时会
自动关闭凭证，避免违反浏览器 CORS 规范）。

前后端接口采用统一的模块化组织，URL 与返回结构保持完全兼容：

- **后端**：`main.py` 只挂载 `api/routers/__init__.py` 的 `api_router`；系统、认证、会话、
  附件与对话五个子路由分别在 `api/routers/` 下独立维护，鉴权统一复用 `api/deps.py`，
  请求体模型按域放在 `api/schemas/`。
- **前端**：`web/api.js` 的 `ApiClient` 按相同业务域封装 `auth / system / conversations /
  uploads / chat` 五组方法，统一注入 `Authorization: Bearer`、解析错误、处理 401 回登录、
  解析 SSE 与下载 ZIP；`web/app.js` 只调用 `ApiClient`，不再散落 `fetch` 与接口路径。

---

## 九、测试与质量

```powershell
ruff check .                    # 代码规范检查
pytest                          # 全量测试（当前 135 项；结束后自动清理 test_ 前缀数据）
python -m compileall -q main.py api config graph models prompts services scripts evaluation tests
node --check web/api.js         # 统一 API 客户端语法检查
node --check web/app.js         # 前端 JavaScript 语法检查
python -m scripts.evaluate_rag  # RAG 检索评估
python -m evaluation.run_ablation --limit 3   # 消融 dry-run
python -m evaluation.run_defects --buggy-limit 2 --clean-limit 2
```

当前测试集共 **135 项**，覆盖：

- 主链路生成、仅审核、离线兜底、模型 JSON 对象校验与生成结果重试；
- 用户认证与隔离：bcrypt 随机盐哈希、标准三段式 HS256 JWT 解码/篡改/过期拒绝、注册自动登录、重复用户名 409、错误密码 401、当前用户资料读取与修改、改密后旧密码失效，以及双用户会话 CRUD 隔离（读取/重命名/删除/聊天复用他人会话均拒绝，`tests/test_auth.py`）；
- 对话融合：意图规则分类（聊天/生成/审核）、`scope=generate` 与 `scope=review` 分流、只审核模式拦截生成需求、代码块/自然语言前缀提取代码、`test_code` 传入审核、生成/审核结果摘要进入聊天上下文、`/api/chat/auto` SSE 与空输入校验，以及前端两模式接口约束（`tests/test_chat_mode.py`）；
  提示词证据式审核边界、置信度口径、数据/指令注入防护与生成/修复流程自检；
- 本地 Ollama 无 Key 仍在线、JSON/纯文本请求分流、云端 Key 缺失/空白/未知 provider 自动回退本地 Ollama、显式 Mock 优先级与 `/api/health` 回退状态（`tests/test_local_provider.py`）；
- 需求中断与恢复（`tests/test_interrupt.py`）；
- pytest 失败转阻断项、修复节点拿到失败原因；
- 空测试文件清理、旧 JUnit 报告隔离；
- RAG 查询扩展、SQL 信号命中、混合检索、MMR 与三模式评估指标；
- 三路审查提示词隔离、同问题去重、跨视角冲突检测与第四路仲裁；
- 会话结果 ZIP 导出、`latest/all` 范围与接口错误处理；
- CORS 预检、跨域响应头、导出文件名暴露与 `*` 来源下的凭证兜底（`tests/test_cors.py`）；
- 多语言识别、四语言离线项目、HTML 本地资源检查、路径穿越拒绝、Java/C 非交互运行、多文件 ZIP 结构；
- G1–G5 分组差异、G4 生产图闭环、多采样任务级聚合与置信区间；
- 真实 DOCX/XLSX/XLS/PDF 解析、Excel 原始行号与公式保留、PDF 单页 OCR 异常隔离；
- 图片/扫描 PDF OCR 桩、文本编码、图片 OCR 无文字提示；
- 原始字节 MD5 去重、同名不同内容、重复上传不重写 manifest、清单失败回滚；
- 仅聊天/知识库隔离、损坏清单保护、缺失文本恢复、对话字符预算、multipart 上传和索引失败重试；
- `test_` 前缀测试会话、测试用户/评测批次隔离与收尾清理，避免测试数据在 MySQL 中累积。

`tests/verify_chat_loop.py` 以确定性方式验证“审核 → 测试 → 修复”闭环，不依赖模型当次发挥。
OCR 单元测试使用可重复桩，真实 RapidOCR 中英文识别另行做端到端验证，避免模型初始化拖慢回归套件。

---

## 十、设计原则

1. 核心流程由 LangGraph 编排，节点职责单一、可独立测试，跨节点数据通过共享状态传递；
2. 静态工具负责确定性问题，LLM 负责逻辑/边界/异常的语义审核，pytest 负责最终可执行验证；
3. 收敛判定全部基于结构化结果（评分卡、门禁、pytest），不依赖模型主观判断；
4. 测试失败必须进入审核问题清单，修复建议必须带失败原因，避免“审核通过但测试失败”；
5. RAG 采用确定性混合检索与规则化查询扩展，不依赖在线 embedding 或 LLM 查询重写，结果可复现；
6. 敏感信息（API Key、数据库口令）只从 `.env` 读取，不在代码中硬编码；
7. 超轮次不收敛时 best-effort 输出当前最优代码与未解决清单，不挂起；
8. 附件原件、对话纯文本与 RAG Markdown 分离，MD5 仅用于内容去重，只有用户显式入库的资料才进入长期索引；
9. 前端保持豆包式简洁富文本、用户右/助手左，纯文字、无图片/logo，流式揭示与交互统一维护在 `web/` 下。

### 已知局限（论文 limitation 的直接来源）

1. **多智能体的边界**：spec/security/logic 是同一 LLM 的三种独立提示词调用，共享代码与需求，
   但不是三个独立部署的模型；它们没有各自长期记忆，工具（Ruff/Bandit/ast/pytest）也是共享的。
   系统真正的智能体间交互是“三路候选 → 冲突组 → 第四路仲裁”，论文中应按此边界表述。
2. **RAG 向量不是语义 embedding**：默认使用本地字符 2/3-gram 哈希向量，优点是离线、零依赖、
   可复现，缺点是无法识别同义改写。它在本系统中是“规范条款召回”的轻量方案，不作为语义检索的
   最强基线；若需语义检索，可替换为本地 sentence-transformers，但会增加模型体积与启动时间。
3. **仲裁的增益边界**：G5 的 Pass@1 与 G4 基本持平（91.82% vs 91.52%，逐题 6 胜 7 负 97 平）；
   缺陷集里仲裁的 FPR 32% 也未优于三视角的 30%。仲裁能减少冲突/重复项与修复轮次，但不能
   清除“不冲突的误报”，论文中不能把它写成提升正确率或降低 FPR 的主贡献。
4. **跨模型对比规模有限**：受本机 Ollama CPU/GPU 混合推理速度与云端额度限制，跨模型只完成了
   单题级 smoke，未形成可引用的同规模对比；主实验结论只成立于 DeepSeek 全量数据。
5. **用户研究未做**：仓库未包含 SUS/可用性用户实验；若论文需要，应单独招募 5–10 名受试者并
   预注册问卷与任务脚本，不能把现有 smoke 结果当作可用性证据。

## 许可证

本项目采用 [MIT License](LICENSE)。HumanEval 与 MBPP 评测数据遵循各自上游许可，
详见 `evaluation/datasets/SOURCES.md`。
