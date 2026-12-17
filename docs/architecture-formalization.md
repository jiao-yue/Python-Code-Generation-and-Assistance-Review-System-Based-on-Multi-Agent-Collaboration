# 多智能体协同审查：架构、职责与状态机形式化

本文档把系统从“功能描述”提升为可复现的架构定义，供论文第 3 章与答辩使用。
所有符号与 `graph/chat_graph.py`、`services/chat/chat_llm.py`、`services/review/review_arbiter.py`
的实际实现保持一致；若代码变更，需同步修改本文档与 `docs/requirements-traceability.md`。

## 1. 总体架构

系统采用**共享黑板（shared blackboard）**式多智能体协作：智能体不直接互相聊天，
而是围绕同一个类型化状态 `S` 读写各自的产物。这样既保留“独立上下文审查”的盲区优势，
又避免自由对话带来的上下文膨胀与不可复现。

```mermaid
flowchart LR
    U[用户需求/代码] --> C[需求确认 Agent]
    C -->|存在关键歧义| Q[澄清问题]
    Q -->|用户回答| C
    C -->|需求契约 c| G[生成 Agent]
    K[(RAG 规范库)] --> G
    G -->|代码 f / 测试 t| R1[规范审查 Agent]
    G -->|代码 f / 测试 t| R2[安全审查 Agent]
    G -->|代码 f / 测试 t| R3[逻辑审查 Agent]
    R1 --> D[确定性去重]
    R2 --> D
    R3 --> D
    D -->|存在跨视角冲突| A[仲裁 Agent]
    D -->|无冲突| M[报告合并]
    A --> M
    T[静态工具 Ruff/Bandit/ast] --> M
    M -->|审核报告 R| X[pytest 执行器]
    X -->|全绿| F[完成]
    X -->|失败且未超轮次| P[修复 Agent]
    P -->|新版本 f'| R1
    X -->|达到上限| B[最佳努力结束]
```

**关键边界**：`R1/R2/R3` 各自只拿到“代码 + 需求契约 + 测试”，不携带生成阶段的推理；
三者是同一模型的不同提示词与独立调用，不是三个独立部署的模型。静态工具与 pytest
是确定性组件，不参与“智能体投票”。这一点在论文中必须如实表述，避免夸大“多智能体”含义。

## 2. 状态定义

设一次运行的状态为七元组：

\[
S = (r,\ c,\ f,\ t,\ R,\ P,\ k)
\]

| 符号 | 含义 | 代码字段 |
| --- | --- | --- |
| \(r\) | 用户原始需求 | `raw_requirement` |
| \(c\) | 结构化需求契约（含验收标准） | `confirmed` |
| \(f\) | 当前代码/项目文件集合 | `solution_code` / `project_files` |
| \(t\) | 当前测试代码 | `test_code` |
| \(R\) | 审核报告（问题集合、评分卡、知识命中） | `review` |
| \(P\) | 最近一次 pytest/编译结果 | `pytest_result` |
| \(k\) | 运行配置（并行开关、仲裁开关、最大轮次） | `settings` / `arbitration` |

版本历史单独记为 \(V = (v_0, v_1, \ldots, v_n)\)，每个版本包含当轮代码、测试、审核报告与
pytest 结果，用于回退、导出与论文中的“每轮收敛”分析。

## 3. 状态机

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> CLARIFY: generate 模式
    INIT --> REVIEW_ONLY: review 模式

    CLARIFY --> ASK: questions 非空
    ASK --> CLARIFY: 用户提交回答
    CLARIFY --> GENERATE: questions 为空

    GENERATE --> REVIEW
    REVIEW --> TEST
    TEST --> FINISH: gate(S)=true
    TEST --> FIX: gate(S)=false 且 round < MAX_ROUNDS
    FIX --> REVIEW: 新版本
    TEST --> BEST_EFFORT: 达到轮次上限仍失败

    REVIEW_ONLY --> TEST_ONLY
    TEST_ONLY --> FINISH_REVIEW

    FINISH --> [*]
    BEST_EFFORT --> [*]
    FINISH_REVIEW --> [*]
```

状态转移函数记为 \(\delta: S \times A \rightarrow S\)，其中动作集合
\(A = \{\text{clarify}, \text{generate}, \text{review}, \text{test}, \text{fix}, \text{finish}\}\)。
`review`、`test`、`fix` 构成一个闭环，最多执行 `MAX_ROUNDS` 次（默认 3）。

## 4. 质量门禁与收敛

审核报告中的问题按严重度分为阻断、主要、次要。定义门禁：

\[
\mathrm{gate}(S) = \left( \nexists\, i \in R.\text{items} : i.\text{severity} \in \{\text{阻断}, \text{主要}\} \right) \land P.\text{all\_green}
\]

只有 `gate(S)=true` 才进入 `FINISH`；否则在轮次未耗尽时进入 `FIX`，耗尽后进入
`BEST_EFFORT` 并保留当前最优版本。该定义与 `_assemble_report`、`route_after_test`
的实现一致。

> 口径说明：`ReviewScorecard.gate_passed` 只把“阻断”视为硬门禁，是评分卡展示口径；
> 状态机的收敛判定使用 `CodeReviewReport.passed`（无阻断/主要）+ pytest 全绿，即上式。

## 5. 三视角审查与仲裁

### 5.1 三视角职责

| 视角 | 关注对象 | 明确不关注 |
| --- | --- | --- |
| `spec` | PEP8、命名、类型注解、docstring、重复代码、可维护性 | 算法正确性、安全漏洞 |
| `security` | eval/exec、注入、反序列化、密钥泄露、路径穿越、不安全文件/网络操作 | 纯风格、纯功能边界 |
| `logic` | 需求与验收标准、边界/空值/类型处理、算法正确性、返回值契约 | 纯风格、安全利用链 |

三路并行执行，单路失败不丢弃其它路结果；三路全部失败时回退一次串行 `review_code`。

### 5.2 冲突组定义

对三路产出的问题集合 \(I = I_{spec} \cup I_{security} \cup I_{logic}\)，定义冲突关系：

\[
i \sim j \iff \begin{cases}
i.\text{file} = j.\text{file} \\
|i.\text{line} - j.\text{line}| \le 1 \\
\max\left(\mathrm{sim}(i.\text{type}, j.\text{type}),\ \mathrm{sim}(i.\text{desc}, j.\text{desc})\right) \ge 0.35
\end{cases}
\]

其中 \(\mathrm{sim}\) 为字符二元组 Jaccard 相似度（`services/review/review_arbiter.py`）。
冲突组 \(G\) 还需满足：至少来自两个视角，且组内严重度或问题类型不完全一致。
只有这样的组才进入仲裁；无冲突时**不调用仲裁模型**，额外成本为 0。

### 5.3 仲裁决策

仲裁智能体对每组 \(G\) 输出：

\[
d(G) = \{(i, \text{keep/drop}, \text{severity}) \mid i \in G\}
\]

约束：

1. 只能保留或删除已有候选，不能新增问题；
2. 安全问题有代码证据时不得删除、不得降为次要；
3. 整组可全部删除（用于抑制三路共同误报），但裁决格式非法时回退保留最严重一条；
4. 单次最多处理 `REVIEW_ARBITRATION_MAX_GROUPS` 组（默认 6），超出部分走确定性去重。

这使仲裁成为“有边界的第四路智能体”，而不是每轮固定增加的调用。

### 5.4 成本上界

设三视角调用数为 3，修复轮次为 \(n\)，则单次运行 LLM 调用数上界为：

\[
C \le 1 + 3(n+1) + n \cdot \mathbf{1}[\text{存在冲突}] + 1
\]

其中第一项为需求确认（评测中由 `confirmed_override` 跳过），最后一项为按需仲裁。
G4 关闭仲裁时 \(C \le 1 + 3(n+1)\)；G5 打开仲裁时最多多 1 次/轮。

## 6. 职责矩阵

| 组件 | 输入 | 输出 | 是否 LLM | 独立上下文 | 可独立失败 |
| --- | --- | --- | --- | --- | --- |
| 需求确认 | 原始需求、用户回答 | 需求契约 | 是 | 是 | 是（回退原文） |
| 生成 | 需求契约、RAG 命中 | 代码、测试 | 是 | 是 | 是（离线骨架） |
| 规范审查 | 代码、需求、测试 | 问题列表 | 是 | 是 | 是 |
| 安全审查 | 代码、需求、测试 | 问题列表 | 是 | 是 | 是 |
| 逻辑审查 | 代码、需求、测试 | 问题列表 | 是 | 是 | 是 |
| 仲裁 | 冲突组、带行号代码、需求 | keep/drop/severity | 是 | 是 | 是（回退去重） |
| 静态工具 | 代码 | 规则问题 | 否 | — | 是（空结果） |
| pytest | 代码、测试 | 通过/失败/traceback | 否 | — | 是（阻断项） |
| 修复 | 问题清单、代码、测试 | 新版本 | 是 | 是 | 是（保留原版） |

## 7. 与“独立智能体”批评的对应

评审意见指出：三路审查本质是同一 LLM 的三个提示词，智能体间没有独立记忆、工具与交互。
本系统的准确定位是：

- **有独立上下文**：每次审查调用不共享生成阶段的推理，减少确认偏差；
- **无独立记忆**：不维护每个智能体的长期记忆，依赖共享黑板中的类型化产物；
- **工具共享**：Ruff/Bandit/ast/pytest 是共享确定性组件，不按智能体拆分；
- **有交互**：仲裁智能体读取三路冲突组并做显式裁决，这是智能体间的结构化交互，
  但交互粒度仅为“问题候选”，不是自由对话。

论文中应将贡献表述为“**结构化多视角审查 + 有界仲裁**”，而不是“三个独立智能体”。
这既符合代码事实，也能把评审意见转化为明确的架构边界与消融变量（G4 vs G5）。

## 8. RAG 检索的定位与边界

本系统默认的“向量”是**本地字符 2/3-gram 哈希向量**，不是语义 embedding。其设计目标是：

- 离线、零额外模型依赖、索引可重建、结果可复现；
- 用 BM25 + 哈希向量 + 查询扩展 + MMR 召回规范条款，而不是做开放域语义搜索。

因此它不能识别“同义改写但字面无重叠”的查询，这是明确的 limitation。若论文需要语义检索
基线，可将 `services/rag/rag_retriever.py` 的向量后端替换为本地 `sentence-transformers`
（如 `all-MiniLM-L6-v2`），并保持 BM25 与 MMR 不变；替换后必须重新跑 RAG 评估的 20 条标注查询，
不能沿用当前哈希向量下的 Recall/MRR 数值。

## 9. 依赖分层与可维护性

包级依赖方向固定如下，不允许反向引用：

```text
main.py ───────────► api
api ───────────────► graph ───────────────► services ───────────────► models
 │                     │                        │
 └──► services         └──► models              └──► prompts ─────────► models
 evaluation ──────────► graph / services / models
```

- `main.py` 是唯一启动入口（也可用 `uvicorn main:app` 启动），只负责解析参数并运行应用；
- `main.py` 集中负责应用创建、CORS、静态资源与启动；`api/` 接入层按模块组织：`deps.py` 统一 JWT 鉴权依赖、`routers/`（system/auth/conversations/uploads/chat）按业务域提供路由并由 `routers/__init__.py` 汇总为 `/api` 路由、`schemas/` 按域存放请求模型、`streaming.py` 提供 SSE 工具；前端 `web/api.js` 以 `ApiClient` 按同名业务域统一封装请求
  只做 HTTP/SSE 适配与参数校验，不直接实现审核、修复或实验逻辑；
- `graph/chat_graph.py` 负责节点编排与条件边，节点内部调用 `services`；
- `services` 按功能分为 `chat/`（模型与对话）、`review/`（审查与静态分析）、`rag/`（检索增强）、
  `files/`（附件解析与上传）、`runtime/`（工作区与执行）、`export/`（导出）、`maintenance/`（维护清理）；
- `models` 只放 Pydantic/枚举等纯数据结构，不反向依赖业务服务；
- `prompts` 只依赖 `models`，避免与 `services` 形成包级循环。

本轮审计用 AST 扫描了所有项目内 `.py` 的包级导入：在把 `LANGUAGE_LABELS` 从
`services/chat/language_detect.py` 上移到 `models/common.py` 后，**包级循环依赖为 0**。

需要说明的维护性热点：`graph/chat_graph.py`（约 1100 行）与 `prompts/chat_prompts.py`
（约 870 行）仍是较大的单文件。当前按“节点/提示词族”组织，测试覆盖完整；若后续继续扩展，
建议按 `graph/nodes/` 与 `prompts/generate|review|fix` 拆分，而不是在现有文件里继续堆叠。
