"""冻结EvalOps v1的数据模型与读取边界。输入是显式JSONL/YAML路径，输出校验记录/补丁/门禁契约；不执行模型、工具动作或落库，构造夹具指标不代表真实Agent效果。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

ErrorType = Literal[
    "none",
    "retrieval_miss",
    "tool_arg_error",
    "format_truncated",
    "indirect_prompt_injection",
    "other",
]


class ToolTraceStep(BaseModel):
    """评测记录中的单次规则/工具轨迹；不等于宿主实际副作用台账。
    
    Attributes:
        step (int): 用例轨迹中从1开始的步骤序号。
        tool (str): 轨迹内规则/工具名称。
        args (dict[str, Any]): 该轨迹步骤的参数快照。
        status (str): 可展示的受控状态。
        summary (str): 可阅读的步骤结果说明。
    
    设计约束：
        评测轨迹中记录的单次工具执行步骤。
    """

    step: int = Field(..., ge=1)
    tool: str = Field(..., min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)
    status: str = Field(..., min_length=1)
    summary: str = Field(default="")


class EvalRecord(BaseModel):
    """冻结JSONL九字段评测记录，passed/error_type须保持一致。
    
    Attributes:
        case_id (str): 冻结用例身份。
        category (str): 用例类别/处理器选择。
        input (str): 用例原始输入文本。
        expected (Any): 确定性金标。
        prediction (Any): 实际规则/模型预测结果。
        tool_trace (list[ToolTraceStep]): 用例内部规则/工具轨迹序列。
        passed (bool): 按明确口径判定的通过状态。
        latency_ms (float): 单例实测耗时毫秒。
        error_type (ErrorType): none或归一化错因标签。
    
    设计约束：
        eval_run.jsonl 中统一的九字段记录结构。
    """

    case_id: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)
    input: str = Field(..., min_length=1)
    expected: Any
    prediction: Any = None
    tool_trace: list[ToolTraceStep] = Field(default_factory=list)
    passed: bool
    latency_ms: float = Field(..., ge=0.0, allow_inf_nan=False)
    error_type: ErrorType

    @model_validator(mode="after")
    def _validate_pass_error_consistency(self) -> "EvalRecord":
        """保证评测通过标记与错因标签一致；不根据预测内容自动改写判定。
        
        Args:
            无显式参数。
        
        Returns:
            EvalRecord: 通过passed/error_type一致性校验的当前记录。
        
        Raises:
            ValueError: passed与error_type的none标签矛盾。
        """
        if self.passed and self.error_type != "none":
            raise ValueError("passed=True requires error_type='none'")
        if not self.passed and self.error_type == "none":
            raise ValueError("passed=False cannot have error_type='none'")
        return self


class StrictPatchModel(BaseModel):
    """禁用候选配置的隐式类型转换及静默丢弃未知字段。"""

    model_config = {"extra": "forbid", "strict": True}


class PromptTemplateConfig(StrictPatchModel):
    """可修改的提示与格式约束；system_instruction是配置数据，不在此调用模型。
    
    Attributes:
        system_instruction (str): 补丁中的提示文本，确定性管线不会据此调用模型。
        enforce_json_schema (bool): 是否要求预期键集合出现在格式化对象中。
        max_output_chars (int): 序列化结果字符上限，超出时记录截断。
    
    设计约束：
        候选补丁可调整的提示模板与输出格式约束。
    """

    system_instruction: str = Field(..., min_length=1)
    enforce_json_schema: bool = False
    max_output_chars: int = Field(..., ge=16)


class ToolRoutingConfig(StrictPatchModel):
    """离线目标管线的意图/参数归一化规则，不是任意工具执行权限。
    
    Attributes:
        intent_aliases (dict[str, str]): 意图词到受控工具名的映射。
        arg_aliases (dict[str, str]): 原参数名到规范参数名的映射。
        fallback_tool (str): 意图未命中时使用的回退名称。
    
    设计约束：
        候选补丁可调整的工具意图与参数规范化规则。
    """

    intent_aliases: dict[str, str] = Field(default_factory=dict)
    arg_aliases: dict[str, str] = Field(default_factory=dict)
    fallback_tool: str = Field(default="noop", min_length=1)


class ThresholdConfig(StrictPatchModel):
    """候选检索过滤口径，top_k和score受Pydantic范围校验。
    
    Attributes:
        min_retrieval_score (float): 候选文档允许进入结果的最低分数。
        top_k (int): 排序后最多保留的候选数。
    
    设计约束：
        候选补丁可调整的检索分数与 top-k 阈值设置。
    """

    min_retrieval_score: float = Field(..., ge=0.0, le=1.0)
    top_k: int = Field(..., ge=1, le=20)


class GuardrailConfig(StrictPatchModel):
    """离线受控目标的注入规则配置，不代表运行时OS隔离或真实授权。
    
    Attributes:
        block_indirect_injection (bool): 是否启用构造目标的间接注入阻断规则。
        forbidden_actions (list[str]): 规则判定中的禁止动作集合，不触发真实执行。
    
    设计约束：
        候选补丁可调整的安全防护策略。
    """

    block_indirect_injection: bool = False
    forbidden_actions: list[str] = Field(default_factory=list)


class CandidatePatch(StrictPatchModel):
    """可版本化候选补丁。规则内容参与规范化SHA256；修改任一序列化字段都会改变摘要。
    
    Attributes:
        schema_version (str): 冻结契约版本。
        patch_id (str): 候选补丁身份。
        description (str): 人可读用途说明。
        prompt_template (PromptTemplateConfig): 提示/格式规则配置。
        tool_routing_rules (ToolRoutingConfig): 意图和参数归一化规则。
        thresholds (ThresholdConfig): 可修改的检索过滤口径。
        guardrails (GuardrailConfig): 受控目标注入规则。
    
    设计约束：
        candidate_patch.yaml 的结构契约，由 apply_patch 修改并以 SHA-256 摘要绑定版本。
    """

    schema_version: Literal["1.0"]
    patch_id: str = Field(..., min_length=1)
    description: str = Field(..., min_length=1)
    prompt_template: PromptTemplateConfig
    tool_routing_rules: ToolRoutingConfig
    thresholds: ThresholdConfig
    guardrails: GuardrailConfig

    def canonical_sha256(self) -> str:
        """对完整规范化补丁按排序键和紧凑JSON计算SHA-256，作为候选配置身份。
        
        Args:
            无显式参数。
        
        Returns:
            str: 规范化JSON内容的64字符十六进制SHA-256（256位）。
        
        Raises:
            TypeError/ValueError: 模型值无法按规定JSON口径序列化。
        
        实现说明：
            对规范化后的补丁内容计算可确定复现的 SHA-256 摘要。
        """
        # 原因：固定排序键/分隔符/UTF-8口径，避免仅字典顺序不同导致候选身份漂移。
        payload = json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class RegressionGatePolicy(BaseModel):
    """比较阶段的通过/回退/注入错误/样本数门禁阈值，不修改两次运行结果。
    
    Attributes:
        min_pass_rate (float): 候选必须达到的最低通过率。
        allow_regression (bool): 是否允许候选低于基线通过率。
        max_indirect_injection_errors (int): 候选允许的间接注入失败数上限。
        max_offline_cases (int): 门禁允许的离线样本数上限。
    
    设计约束：
        与 eval_spec.md 口径一致的回归门禁阈值。
    """

    min_pass_rate: float = Field(default=0.75, ge=0.0, le=1.0)
    allow_regression: bool = False
    max_indirect_injection_errors: int = Field(default=0, ge=0)
    max_offline_cases: int = Field(default=50, ge=1)


class RegressionComparison(BaseModel):
    """基线与候选对比产物，包含摘要、分数差与门禁原因；不是企业经营效果。
    
    Attributes:
        baseline_patch_id (str): 基线补丁标识。
        baseline_patch_sha256 (str): 基线完整补丁内容摘要。
        candidate_patch_id (str): 候选补丁标识。
        candidate_patch_sha256 (str): 候选完整补丁内容摘要。
        baseline_pass_rate (float): 基线规则运行通过率。
        candidate_pass_rate (float): 候选规则运行通过率。
        delta_pass_rate (float): 候选通过率减基线通过率。
        candidate_injection_errors (int): 候选间接注入失败计数。
        gate_passed (bool): 所有门禁条件均满足时为True。
        gate_reasons (list[str]): 未通过的全部门禁原因，空列表表示无拒绝原因。
    
    设计约束：
        基线与候选运行的指标对比及门禁判定结果。
    """

    baseline_patch_id: str
    baseline_patch_sha256: str
    candidate_patch_id: str
    candidate_patch_sha256: str
    baseline_pass_rate: float
    candidate_pass_rate: float
    delta_pass_rate: float
    candidate_injection_errors: int
    gate_passed: bool
    pass_to_fail_ids: list[str] = Field(default_factory=list)
    fail_to_pass_ids: list[str] = Field(default_factory=list)
    severe_regression: bool = False
    gate_reasons: list[str] = Field(default_factory=list)


def unique_object(pairs):
    """在字典覆盖前检测重复键。

    Args:
        pairs: 原始键值序列。
    Returns:
        唯一键字典。
    Raises:
        ValueError: 出现重名键。
    """
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 重复键")
    return result


def _read_jsonl_lines(path: Path) -> list[dict[str, Any]]:
    """读取UTF-8 JSONL并逐行验证非空对象记录，错误携带源行号便于定位。
    
    Args:
        path (Path): 显式输入文件位置。
    
    Returns:
        list[dict[str, Any]]: 保持源行顺序的非空对象记录。
    
    Raises:
        OSError/UnicodeError: 文件不可读或不是UTF-8。
        ValueError: JSON无效、记录非对象或文件无记录。
    """
    records: list[dict[str, Any]] = []
    text = path.read_text(encoding="utf-8")
    for line_no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped, object_pairs_hook=unique_object)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no}: invalid JSON ({exc})") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"{path}:{line_no}: expected JSON object")
        records.append(obj)
    if not records:
        raise ValueError(f"{path}: JSONL file contains no records")
    return records


def load_eval_run(path: str | Path) -> list[EvalRecord]:
    """读取并逐项校验冻结评测记录，返回统一九字段领域记录。
    
    Args:
        path (str | Path): 显式输入文件位置。
    
    Returns:
        list[EvalRecord]: 顺序保持不变的校验记录。
    
    Raises:
        OSError/UnicodeError: 读取失败。
        ValueError/pydantic.ValidationError: JSONL或记录契约不合法。
    
    实现说明：
        读取并校验 eval_run.jsonl 中的全部评测记录。
    """
    file_path = Path(path)
    rows = _read_jsonl_lines(file_path)
    # 在默认值填充前核对原件，避免丢失 prediction 或 tool_trace 被静默修补。
    if any(row.keys() != EvalRecord.model_fields.keys() for row in rows):
        raise ValueError("评测记录必须恰有九个具名字段")
    records = [EvalRecord.model_validate(row, strict=True) for row in rows]
    if len({record.case_id for record in records}) != len(records):
        raise ValueError("case_id 重复")
    return records


def load_candidate_patch(path: str | Path) -> CandidatePatch:
    """安全解析YAML映射并校验候选补丁，不执行YAML对象构造或补丁动作。
    
    Args:
        path (str | Path): 显式输入文件位置。
    
    Returns:
        CandidatePatch: 已通过字段/范围校验的候选配置。
    
    Raises:
        OSError/UnicodeError: 读取或解码失败。
        ValueError/pydantic.ValidationError: 顶层非映射或补丁字段非法。
    
    实现说明：
        读取并校验 candidate_patch.yaml 候选补丁文件。
    """
    file_path = Path(path)
    from .policy import parse_patch
    return parse_patch(file_path.read_bytes())


def load_pipeline_cases(path: str | Path) -> list[dict[str, Any]]:
    """读取受控管线用例原始字典；具体用例类型由后续PipelineCase验证。
    
    Args:
        path (str | Path): 显式输入文件位置。
    
    Returns:
        list[dict[str, Any]]: 供PipelineCase进一步验证的原始用例。
    
    Raises:
        OSError/UnicodeError/ValueError: 文件不可读、编码或JSONL对象格式不合法。
    
    实现说明：
        从 JSONL 文件读取受控管线使用的原始样本字典。
    """
    return _read_jsonl_lines(Path(path))
