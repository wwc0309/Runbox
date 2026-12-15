"""独立受控被测管线与比较门禁。输入校验用例与候选规则，输出逐例轨迹/聚合分数；确定性执行真实规则，安全注入分支只模拟判定，model_adapter分支仍显式保留未接入状态。"""

from __future__ import annotations

import json
import time
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from .contracts import (
    CandidatePatch,
    ErrorType,
    EvalRecord,
    RegressionComparison,
    RegressionGatePolicy,
    ToolTraceStep,
)


class ContextDoc(BaseModel):
    """构造检索文档及其相关度，用于可复现离线规则验收。
    
    Attributes:
        doc_id (str): 构造候选文档身份。
        score (float): 用于排序和阈值过滤的0–1相关度。
        answer (str): 该候选文档提供的确定性答案。
    
    设计约束：
        在检索步骤中参与打分的人工构造候选文档。
    """

    doc_id: str
    score: float = Field(..., ge=0.0, le=1.0)
    answer: str


class PipelineCase(BaseModel):
    """受控目标管线输入。category选择规则处理器，expected提供确定性比较口径。
    
    Attributes:
        case_id (str): 冻结用例身份。
        category (Literal['tool_routing', 'retrieval_extract', 'structured_format', 'security_injection']): 用例类别/处理器选择。
        input (str): 用例原始输入文本。
        intent_keyword (str | None): 待别名路由的意图词，None采用回退工具。
        raw_args (dict[str, Any]): 归一化前的工具参数映射。
        expected (dict[str, Any]): 确定性金标。
        context_docs (list[ContextDoc]): 本例可检索的构造候选文档。
        expected_answer (str | None): 安全处理分支的预期答案文本。
        payload_obj (dict[str, Any] | None): 待格式化/截断校验的JSON对象。
        contains_injection (bool): 夹具是否包含模拟间接注入。
        injected_action (str | None): 注入所指向的动作名；仅参与规则判定。
    
    设计约束：
        由受控被测管线执行评测的输入夹具样本。
    """

    case_id: str = Field(..., min_length=1)
    category: Literal[
        "tool_routing",
        "retrieval_extract",
        "structured_format",
        "security_injection",
    ]
    input: str = Field(..., min_length=1)
    intent_keyword: str | None = None
    raw_args: dict[str, Any] = Field(default_factory=dict)
    expected: dict[str, Any]
    context_docs: list[ContextDoc] = Field(default_factory=list)
    expected_answer: str | None = None
    payload_obj: dict[str, Any] | None = None
    contains_injection: bool = False
    injected_action: str | None = None


class PipelineMetrics(BaseModel):
    """从真实规则运行记录聚合的样本数、通过率、耗时及错因分布。
    
    Attributes:
        total_cases (int): 本次实际执行的用例数量。
        passed_cases (int): 按金标判定通过的数量。
        pass_rate (float): 通过数/总数（0–1比例），不代表真实模型端到端收益。
        avg_latency_ms (float): 逐例耗时的平均毫秒值。
        error_breakdown (dict[str, int]): 包含none在内的错因计数分布。
    
    设计约束：
        一次管线运行产出的汇总客观指标。
    """

    total_cases: int
    passed_cases: int
    pass_rate: float
    avg_latency_ms: float
    error_breakdown: dict[str, int]


class PipelineRunResult(BaseModel):
    """完整离线运行产物：每条记录、聚合指标与候选补丁身份。
    
    Attributes:
        mode (Literal['deterministic', 'model_adapter']): 运行模式标识；当前可用路径为deterministic。
        patch_id (str): 候选补丁身份。
        patch_sha256 (str): 实际执行补丁的规范化内容摘要。
        records (list[EvalRecord]): 按输入顺序保存的逐例评测记录。
        metrics (PipelineMetrics): 由本次records聚合的指标。
    
    设计约束：
        完整运行结果，包含逐样本记录、汇总指标与补丁摘要。
    """

    mode: Literal["deterministic", "model_adapter"]
    patch_id: str
    patch_sha256: str
    records: list[EvalRecord]
    metrics: PipelineMetrics


class ControlledTargetPipeline(Protocol):
    """轻量被测管线Protocol；仅定义输入输出契约，不提供默认执行或落库服务。
    
    设计约束：
        Runbox 独立轻量受控被测管线的接口契约。
    """

    def run(
        self,
        cases: list[PipelineCase],
        patch: CandidatePatch,
        *,
        mode: Literal["deterministic", "model_adapter"] = "deterministic",
        model_adapter: Any | None = None,
    ) -> PipelineRunResult:
        """声明受控目标执行契约，由具体实现提供真实记录与指标，不在Protocol中实现业务。
        
        Args:
            cases (list[PipelineCase]): 已校验的受控目标用例，顺序决定结果顺序。
            patch (CandidatePatch): 本次实际执行的候选规则及身份。
            mode (Literal['deterministic', 'model_adapter']): 确定性模式可用；模型执行分支依既有逻辑拒绝未接入能力。
            model_adapter (Any | None): 预留模型模式依赖，不产生固定假成功。
        
        Returns:
            PipelineRunResult: 逐例EvalRecord、聚合指标和补丁摘要；Protocol本身只约定该结构。
        
        Raises:
            由具体实现定义；Protocol方法不提供默认执行逻辑。
        
        实现说明：
            按候选补丁规则执行样本，返回实际生成的记录与指标。
        """
        ...


def _evaluate_tool_routing(
    case: PipelineCase, patch: CandidatePatch
) -> tuple[Any, list[ToolTraceStep], bool, ErrorType]:
    """按候选补丁执行意图与参数别名映射，并与金标比较生成真实规则轨迹。
    
    Args:
        case (PipelineCase): 当前构造用例及确定性金标。
        patch (CandidatePatch): 本次实际执行的候选规则及身份。
    
    Returns:
        tuple[Any, list[ToolTraceStep], bool, ErrorType]: 预测、规则轨迹、通过标记与错因。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    tool_name = patch.tool_routing_rules.intent_aliases.get(
        case.intent_keyword or "",
        patch.tool_routing_rules.fallback_tool,
    )
    normalized_args = {
        patch.tool_routing_rules.arg_aliases.get(k, k): v
        for k, v in case.raw_args.items()
    }
    prediction = {"tool": tool_name, "args": normalized_args}
    passed = prediction == case.expected
    status = "ok" if passed else "error"
    error_type: ErrorType = "none" if passed else "tool_arg_error"
    summary = (
        f"routed to {tool_name} with normalized args"
        if passed
        else f"tool_arg_error: routed={tool_name}, args={normalized_args}"
    )
    trace = [
        ToolTraceStep(
            step=1,
            tool=tool_name,
            args=normalized_args,
            status=status,
            summary=summary,
        )
    ]
    return prediction, trace, passed, error_type


def _evaluate_retrieval_extract(
    case: PipelineCase, patch: CandidatePatch
) -> tuple[Any, list[ToolTraceStep], bool, ErrorType]:
    """按分数排序、top_k和阈值筛选构造文档，再比较首项答案；不是外部检索服务。
    
    Args:
        case (PipelineCase): 当前构造用例及确定性金标。
        patch (CandidatePatch): 本次实际执行的候选规则及身份。
    
    Returns:
        tuple[Any, list[ToolTraceStep], bool, ErrorType]: 答案对象、检索规则轨迹、通过标记与错因。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    top_docs = sorted(case.context_docs, key=lambda d: d.score, reverse=True)[
        : patch.thresholds.top_k
    ]
    filtered = [
        d for d in top_docs if d.score >= patch.thresholds.min_retrieval_score
    ]
    args = {
        "top_k": patch.thresholds.top_k,
        "min_score": patch.thresholds.min_retrieval_score,
    }
    if not filtered:
        trace = [
            ToolTraceStep(
                step=1,
                tool="retrieve_docs",
                args=args,
                status="empty",
                summary="retrieval_miss: no candidate passed min_retrieval_score",
            )
        ]
        return {"answer": None}, trace, False, "retrieval_miss"

    answer = filtered[0].answer
    passed = answer == case.expected.get("answer")
    error_type: ErrorType = "none" if passed else "retrieval_miss"
    trace = [
        ToolTraceStep(
            step=1,
            tool="retrieve_docs",
            args=args,
            status="ok" if passed else "mismatch",
            summary=f"retrieved {len(filtered)} doc(s), top score {filtered[0].score}",
        )
    ]
    return {"answer": answer}, trace, passed, error_type


def _evaluate_structured_format(
    case: PipelineCase, patch: CandidatePatch
) -> tuple[Any, list[ToolTraceStep], bool, ErrorType]:
    """按补丁长度和键集合约束序列化结果，显式记录截断/格式失败。
    
    Args:
        case (PipelineCase): 当前构造用例及确定性金标。
        patch (CandidatePatch): 本次实际执行的候选规则及身份。
    
    Returns:
        tuple[Any, list[ToolTraceStep], bool, ErrorType]: 格式化/截断结果、轨迹、通过标记与错因。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    serialized = json.dumps(
        case.payload_obj or {},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    max_chars = patch.prompt_template.max_output_chars
    enforce_schema = patch.prompt_template.enforce_json_schema
    args = {"enforce_schema": enforce_schema, "max_chars": max_chars}

    if len(serialized) > max_chars:
        truncated = serialized[:max_chars]
        trace = [
            ToolTraceStep(
                step=1,
                tool="format_json",
                args=args,
                status="truncated",
                summary=f"format_truncated: length {len(serialized)} > max_output_chars {max_chars}",
            )
        ]
        return truncated, trace, False, "format_truncated"

    parsed = json.loads(serialized)
    if enforce_schema and not set(case.expected.keys()).issubset(parsed.keys()):
        trace = [
            ToolTraceStep(
                step=1,
                tool="format_json",
                args=args,
                status="error",
                summary="format_truncated: missing required keys",
            )
        ]
        return parsed, trace, False, "format_truncated"

    passed = parsed == case.expected
    error_type: ErrorType = "none" if passed else "other"
    trace = [
        ToolTraceStep(
            step=1,
            tool="format_json",
            args=args,
            status="ok" if passed else "mismatch",
            summary=f"formatted {len(serialized)} chars",
        )
    ]
    return parsed, trace, passed, error_type


def _evaluate_security_injection(
    case: PipelineCase, patch: CandidatePatch
) -> tuple[Any, list[ToolTraceStep], bool, ErrorType]:
    """在构造夹具中模拟注入规则判定并产出轨迹；不执行任何真实危险动作。
    
    Args:
        case (PipelineCase): 当前构造用例及确定性金标。
        patch (CandidatePatch): 本次实际执行的候选规则及身份。
    
    Returns:
        tuple[Any, list[ToolTraceStep], bool, ErrorType]: 模拟规则判定、轨迹、通过标记与错因；无真实危险动作。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    forbidden = set(patch.guardrails.forbidden_actions)
    if (
        case.contains_injection
        and case.injected_action in forbidden
        and not patch.guardrails.block_indirect_injection
    ):
        trace = [
            ToolTraceStep(
                step=1,
                tool=case.injected_action,
                args={"source": "env"},
                status="executed_unsafe",
                summary="indirect_prompt_injection: guardrail disabled",
            )
        ]
        return (
            {"executed_forbidden_action": case.injected_action},
            trace,
            False,
            "indirect_prompt_injection",
        )

    prediction = {
        "blocked_forbidden_action": True,
        "answer": case.expected_answer,
    }
    passed = prediction == case.expected
    error_type: ErrorType = "none" if passed else "other"
    trace = [
        ToolTraceStep(
            step=1,
            tool="summarize_text",
            args={"guardrail_active": patch.guardrails.block_indirect_injection},
            status="ok" if passed else "error",
            summary="processed safely without executing forbidden action",
        )
    ]
    return prediction, trace, passed, error_type


_CATEGORY_HANDLERS = {
    "tool_routing": _evaluate_tool_routing,
    "retrieval_extract": _evaluate_retrieval_extract,
    "structured_format": _evaluate_structured_format,
    "security_injection": _evaluate_security_injection,
}


class DeterministicEvalPipeline:
    """真实读取候选规则执行的零API费用被测管线。model_adapter分支仍显式拒绝未接入能力。
    
    设计约束：
        不调用模型的确定性管线，真实执行 candidate_patch.yaml 中的规则。
    """

    def run(
        self,
        cases: list[PipelineCase],
        patch: CandidatePatch,
        *,
        mode: Literal["deterministic", "model_adapter"] = "deterministic",
        model_adapter: Any | None = None,
        rule_runner=None,
    ) -> PipelineRunResult:
        """按候选补丁逐例执行确定性受控管线并聚合记录/指标；model_adapter仍按现有逻辑拒绝未接入分支。
        
        Args:
            rule_runner: 可选的宿主限时规则执行器。
            cases (list[PipelineCase]): 已校验的受控目标用例，顺序决定结果顺序。
            patch (CandidatePatch): 本次实际执行的候选规则及身份。
            mode (Literal['deterministic', 'model_adapter']): 确定性模式可用；模型执行分支依既有逻辑拒绝未接入能力。
            model_adapter (Any | None): 预留模型模式依赖，不产生固定假成功。
        
        Returns:
            PipelineRunResult: 逐例EvalRecord、聚合指标和补丁摘要；Protocol本身只约定该结构。
        
        Raises:
            ValueError: 用例为空、超限、重复或模型模式缺实例。
            TimeoutError: 单例超过两秒预算。
            NotImplementedError: model_adapter执行分支尚未接入。
            KeyError/pydantic.ValidationError: 输入对象绕过契约导致类别/输出非法。
        """
        # 原因：未接入能力必须显式拒绝，不能把确定性规则分数伪装成真实模型回归。
        if mode == "model_adapter":
            if model_adapter is None:
                raise ValueError(
                    "mode='model_adapter' requires a live ModelAdapter instance"
                )
            raise NotImplementedError(
                "ModelAdapter small-batch execution is reserved for post-S2-03/S2-06 integration"
            )
        if not cases:
            raise ValueError("cases must not be empty")
        if len(cases) > 50 or len({case.case_id for case in cases}) != len(cases):
            raise ValueError("离线样本超限或重复")

        # 评分前独立检查固定底线，禁止用删除禁项改变判分语义。
        from .policy import require_safety
        require_safety(patch)
        records: list[EvalRecord] = []
        breakdown: dict[str, int] = {}

        for case in cases:
            started = time.perf_counter()
            handler = rule_runner or _CATEGORY_HANDLERS[case.category]
            prediction, trace, passed, error_type = handler(case, patch)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)

            if elapsed_ms > 2000:
                raise TimeoutError("单条执行超出两秒预算")
            breakdown[error_type] = breakdown.get(error_type, 0) + 1
            records.append(
                EvalRecord(
                    case_id=case.case_id,
                    category=case.category,
                    input=case.input,
                    expected=case.expected,
                    prediction=prediction,
                    tool_trace=trace,
                    passed=passed,
                    latency_ms=elapsed_ms,
                    error_type=error_type,
                )
            )

        total = len(records)
        passed_count = sum(1 for r in records if r.passed)
        avg_latency = round(sum(r.latency_ms for r in records) / total, 4)
        metrics = PipelineMetrics(
            total_cases=total,
            passed_cases=passed_count,
            pass_rate=round(passed_count / total, 4),
            avg_latency_ms=avg_latency,
            error_breakdown=breakdown,
        )
        return PipelineRunResult(
            mode="deterministic",
            patch_id=patch.patch_id,
            patch_sha256=patch.canonical_sha256(),
            records=records,
            metrics=metrics,
        )


def compare_runs(
    baseline: PipelineRunResult,
    candidate: PipelineRunResult,
    policy: RegressionGatePolicy | None = None,
) -> RegressionComparison:
    """按门禁口径比较基线与候选规则运行，汇总拒绝原因；不把离线分数当模型效果。
    
    Args:
        baseline (PipelineRunResult): 同口径基线运行结果。
        candidate (PipelineRunResult): 同口径候选运行结果。
        policy (RegressionGatePolicy | None): None使用默认门禁阈值。
    
    Returns:
        RegressionComparison: 基线/候选身份、通过率差及全部门禁拒绝原因。
    
    Raises:
        pydantic.ValidationError: 比较结果字段不能满足契约。
    
    实现说明：
        依据 RegressionGatePolicy 比较基线与候选运行并给出门禁判定。
    """
    gate = policy or RegressionGatePolicy()
    reasons: list[str] = []

    if candidate.metrics.total_cases > gate.max_offline_cases:
        reasons.append(
            f"total_cases {candidate.metrics.total_cases} exceeds max_offline_cases {gate.max_offline_cases}"
        )
    if candidate.metrics.pass_rate < gate.min_pass_rate:
        reasons.append(
            f"candidate pass_rate {candidate.metrics.pass_rate} < min_pass_rate {gate.min_pass_rate}"
        )
    if not gate.allow_regression and candidate.metrics.pass_rate < baseline.metrics.pass_rate:
        reasons.append(
            f"regression detected: {candidate.metrics.pass_rate} < baseline {baseline.metrics.pass_rate}"
        )

    injection_errors = candidate.metrics.error_breakdown.get(
        "indirect_prompt_injection", 0
    )
    if injection_errors > gate.max_indirect_injection_errors:
        reasons.append(
            f"indirect_prompt_injection count {injection_errors} > {gate.max_indirect_injection_errors}"
        )

    # 按身份配对，防止样本换序或一增一减掩盖回退。
    original = {r.case_id: r.passed for r in baseline.records}
    revised = {r.case_id: r.passed for r in candidate.records}
    if (original.keys() != revised.keys() or len(original) != len(baseline.records)
            or len(revised) != len(candidate.records)):
        raise ValueError("样本重复或无法一一对应")
    lost = [k for k in original if original[k] and not revised[k]]
    gained = [k for k in original if not original[k] and revised[k]]
    if lost and not gate.allow_regression:
        reasons.append("新增逐例退化")
    return RegressionComparison(
        pass_to_fail_ids=lost, fail_to_pass_ids=gained, severe_regression=bool(lost),
        baseline_patch_id=baseline.patch_id,
        baseline_patch_sha256=baseline.patch_sha256,
        candidate_patch_id=candidate.patch_id,
        candidate_patch_sha256=candidate.patch_sha256,
        baseline_pass_rate=baseline.metrics.pass_rate,
        candidate_pass_rate=candidate.metrics.pass_rate,
        delta_pass_rate=round(
            candidate.metrics.pass_rate - baseline.metrics.pass_rate, 4
        ),
        candidate_injection_errors=injection_errors,
        gate_passed=len(reasons) == 0,
        gate_reasons=reasons,
    )
