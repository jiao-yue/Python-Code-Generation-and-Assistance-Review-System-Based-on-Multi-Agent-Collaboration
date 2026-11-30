"""评测子系统使用的结构化数据模型。

这些模型只服务于 evaluation 包，不进入聊天主链路，避免实验字段污染
ChatPipelineResult。所有字段都设计成可直接写入 JSONL/CSV/MySQL。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class EvaluationTask(BaseModel):
    """一道可执行评测任务。

    test_code 是数据集自带的官方 pytest 代码，评测时不会被模型改写，
    这样 Pass@1 衡量的是实现代码，而不是模型自己写的宽松测试。
    """

    task_id: str = Field(description="全局唯一任务 ID，如 humaneval/0")
    source: Literal["humaneval", "mbpp", "self"] = Field(description="任务来源")
    prompt: str = Field(description="交给生成模型的自然语言需求/函数签名")
    entry_point: str = Field(description="必须实现的函数名")
    test_code: str = Field(description="官方或预置的 pytest 测试代码")
    canonical_solution: str = Field(default="", description="官方参考实现（仅用于核对）")
    category: str = Field(default="general", description="任务类别：general/edge/security")
    metadata: dict[str, Any] = Field(default_factory=dict, description="来源、许可证等附加信息")


class EvaluationRun(BaseModel):
    """一次“任务 × 分组 × 采样”的运行结果。"""

    task_id: str
    group: str = Field(description="G1/G2/G3/G4/G5")
    sample_idx: int = Field(default=0, description="第几次采样，从 0 开始")
    status: str = Field(default="COMPLETED", description="COMPLETED/FAILED/SKIPPED")
    pass_at_1_before: float = Field(default=0.0, ge=0.0, le=1.0)
    pass_at_1_after: float = Field(default=0.0, ge=0.0, le=1.0)
    runnable_before: bool = Field(default=False)
    runnable_after: bool = Field(default=False)
    tests_total: int = Field(default=0)
    tests_passed: int = Field(default=0)
    repair_rounds: int = Field(default=0)
    converged: bool = Field(default=False)
    error: str = Field(default="", description="失败原因；成功时为空")
    solution_code: str = Field(default="", description="最终实现代码")
    test_code: str = Field(default="", description="评测使用的官方测试代码")
    transcript: list[dict[str, Any]] = Field(
        default_factory=list, description="每轮测试/审核的简要记录，便于复核"
    )


class GroupSummary(BaseModel):
    """一个实验组的聚合指标。"""

    group: str
    n_tasks: int
    pass_at_1_before: float
    pass_at_1_after: float
    runnable_rate: float
    test_pass_rate: float
    avg_repair_rounds: float
    convergence_rate: float
    # 多样本扩展字段：n_samples 为每道题的采样次数，run_std 为各采样批次
    # 之间的标准差（反映模型随机性），CI 为任务级 bootstrap 的 95% 区间。
    n_samples: int = Field(default=1, description="每道题的采样次数")
    run_std: float = Field(default=0.0, description="各采样批次 Pass@1 的标准差")
    pass_at_1_after_ci_low: float = Field(default=0.0, description="Pass@1 的 95% CI 下界")
    pass_at_1_after_ci_high: float = Field(default=0.0, description="Pass@1 的 95% CI 上界")
    convergence_ci_low: float = Field(default=0.0, description="收敛率的 95% CI 下界")
    convergence_ci_high: float = Field(default=0.0, description="收敛率的 95% CI 上界")


class SourceSummary(BaseModel):
    """按任务来源拆分的组指标，用于观察基准之间的差异。"""

    group: str
    source: str
    n_tasks: int
    pass_at_1_before: float
    pass_at_1_after: float
    pass_at_1_after_ci_low: float
    pass_at_1_after_ci_high: float


class DefectLabel(BaseModel):
    """缺陷用例中的一条人工标签。"""

    line: int = Field(description="缺陷所在行号")
    category: Literal["spec", "security", "logic", "test"]
    severity: Literal["阻断", "主要", "次要"]
    description: str


class DefectCase(BaseModel):
    """用于检出率/误报率评估的代码用例。"""

    case_id: str
    code: str
    requirement: str = "请审核以下 Python 代码。"
    clean: bool = Field(default=False, description="True 表示干净代码，用于统计误报")
    labels: list[DefectLabel] = Field(default_factory=list, description="注入缺陷的标注")


class DefectMetrics(BaseModel):
    """规则/LLM/联合审查的检出指标。"""

    mode: str = Field(description="rules/llm/combined")
    n_buggy: int
    n_clean: int
    true_positive: int
    false_negative: int
    false_positive: int
    true_negative: int
    recall: float
    false_positive_rate: float
    # 多样本扩展字段：先算每个用例在多次采样中的检出概率，再取多数票汇总；
    # CI 为用例级 Wilson 区间，category_recall 按 spec/security/logic 分视角统计。
    samples: int = Field(default=1, description="每个用例的审查采样次数")
    recall_ci_low: float = Field(default=0.0, description="Recall 的 95% CI 下界")
    recall_ci_high: float = Field(default=0.0, description="Recall 的 95% CI 上界")
    fpr_ci_low: float = Field(default=0.0, description="FPR 的 95% CI 下界")
    fpr_ci_high: float = Field(default=0.0, description="FPR 的 95% CI 上界")
    category_recall: dict[str, float] = Field(
        default_factory=dict, description="分视角召回率：logic/spec/security"
    )
    run_recall_std: float = Field(default=0.0, description="各采样批次 Recall 的标准差")
    run_fpr_std: float = Field(default=0.0, description="各采样批次 FPR 的标准差")
