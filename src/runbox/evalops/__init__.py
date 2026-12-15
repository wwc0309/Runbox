"""evalops包的公开导出边界。这里只重导出已实现契约/函数，不在包导入时自动运行任务；具体输入输出和异常在定义模块说明。"""

from .contracts import (
    CandidatePatch,
    ErrorType,
    EvalRecord,
    GuardrailConfig,
    PromptTemplateConfig,
    RegressionComparison,
    RegressionGatePolicy,
    ThresholdConfig,
    ToolRoutingConfig,
    ToolTraceStep,
    load_candidate_patch,
    load_eval_run,
    load_pipeline_cases,
)
from .pipeline import (
    ControlledTargetPipeline,
    DeterministicEvalPipeline,
    PipelineCase,
    PipelineMetrics,
    PipelineRunResult,
    compare_runs,
)

__all__ = [
    "CandidatePatch",
    "ControlledTargetPipeline",
    "DeterministicEvalPipeline",
    "ErrorType",
    "EvalRecord",
    "GuardrailConfig",
    "PipelineCase",
    "PipelineMetrics",
    "PipelineRunResult",
    "PromptTemplateConfig",
    "RegressionComparison",
    "RegressionGatePolicy",
    "ThresholdConfig",
    "ToolRoutingConfig",
    "ToolTraceStep",
    "compare_runs",
    "load_candidate_patch",
    "load_eval_run",
    "load_pipeline_cases",
]
