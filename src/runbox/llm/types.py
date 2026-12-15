"""模型适配层的稳定数据边界。上游供应商响应只在适配器归一化，下游图仅消费这些契约；用量缺失为None，供应商回传状态必须保全且不进普通日志。"""
from enum import StrEnum
from typing import Any, Literal
from langchain_core.messages import BaseMessage
from pydantic import BaseModel, ConfigDict, Field

class ModelValue(BaseModel):
    """模型边界数据校验基类；允许LangGraph消息对象并隐藏校验错误输入。"""
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True,
                              hide_input_in_errors=True)

class StopReason(StrEnum):
    """归一化终止枚举。unknown、length与refusal均不能被当作可执行工具指令。"""
    STOP = "stop"
    TOOL_CALLS = "tool_calls"
    LENGTH = "length"
    REFUSAL = "refusal"
    UNKNOWN = "unknown"

class ToolCall(ModelValue):
    """完整解析的单次工具请求；原生ID用于结果配对，raw_arguments仅供协议追溯。
    
    Attributes:
        id (str): 稳定原生调用ID。
        name (str): 工具/用例的受控名称。
        arguments (dict[str, Any]): 已解析JSON对象；执行器仍须schema校验。
        raw_arguments (str): 原生参数字符串，保留用于协议追溯。
    """
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, Any]
    raw_arguments: str = Field(repr=False)

class Usage(ModelValue):
    """一次模型回合的可选用量。None表示供应商未给出，0仅表示已知零值，不能相互替代。
    
    Attributes:
        input_tokens (int | None): 输入用量，缺失为None。
        output_tokens (int | None): 输出用量，缺失为None。
        total_tokens (int | None): 供应商总用量，缺失为None。
        cached_tokens (int | None): 输入缓存命中用量；None不同于已知0。
        reasoning_tokens (int | None): 可取得的推理用量，缺失为None。
    """
    input_tokens: int | None = Field(default=None, ge=0, strict=True)
    output_tokens: int | None = Field(default=None, ge=0, strict=True)
    total_tokens: int | None = Field(default=None, ge=0, strict=True)
    cached_tokens: int | None = Field(default=None, ge=0, strict=True)
    reasoning_tokens: int | None = Field(default=None, ge=0, strict=True)

class ProviderState(ModelValue):
    """供应商回传状态，绑定provider/model_id。reasoning_content及extra_state需完整持久化但排除普通repr与日志。
    
    Attributes:
        provider (str): 供应商身份绑定。
        model_id (str): 显式模型身份或供应商报告身份，按契约上下文区分。
        reasoning_content (str | None): 必须回传的供应商状态；不展示到普通repr或日志。
        extra_state (dict[str, Any]): 能力表允许的其他透传字段，不作业务指令。
    """
    provider: str
    model_id: str
    reasoning_content: str | None = Field(default=None, repr=False)
    extra_state: dict[str, Any] = Field(default_factory=dict, repr=False)

class ModelRequest(ModelValue):
    """适配器输入契约；有序LangGraph消息配合工具schema和单回合预算，不包含API密钥。
    
    Attributes:
        messages (tuple[BaseMessage, ...]): LangGraph有序消息，调用/结果按ID完整保留。
        tools (tuple[dict[str, Any], ...]): 本回合可见的原生function工具声明。
        tool_choice (Literal['auto', 'none', 'required'] | None): auto/none/required选择策略；None不发送该字段。
        max_tokens (int): 单回合输出token预算。
        timeout_seconds (float): 单回合整体异步超时秒数。
    """
    messages: tuple[BaseMessage, ...]
    tools: tuple[dict[str, Any], ...] = ()
    tool_choice: Literal["auto", "none", "required"] | None = None
    max_tokens: int = Field(default=1024, gt=0)
    timeout_seconds: float = Field(default=30.0, gt=0)

class ModelTurn(ModelValue):
    """适配器输出契约；文本可与调用共存。调用可执行性由stop_reason和执行器共同控制。
    
    Attributes:
        assistant_text (str): 可交付的文本内容；纯工具调用回合可为空。
        tool_calls (tuple[ToolCall, ...]): 完整校验的有序原生工具调用。
        stop_reason (StopReason): 归一化停止原因；未知/截断/拒绝不可视为正常执行。
        raw_finish_reason (str | None): 保留原始终止标记供脱敏诊断。
        usage (Usage): 本回合可选用量快照。
        model_id (str): 显式模型身份或供应商报告身份，按契约上下文区分。
        provider_state (ProviderState): 绑定供应商和请求模型的回传状态，排除普通repr。
    """
    assistant_text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    stop_reason: StopReason
    raw_finish_reason: str | None = None
    usage: Usage = Field(default_factory=Usage)
    model_id: str
    provider_state: ProviderState = Field(repr=False)

ErrorKind = Literal["auth", "rate_limit", "timeout", "network", "context_overflow",
                    "protocol_error", "unknown"]

class ModelError(Exception):
    """归一化脱敏异常，不保存供应商原始错误正文；retryable仅为重试建议，不自动重试业务。
    
    设计约束：
        不得保留供应商原始异常、响应正文、请求内容或其中可能存在的秘密信息。
    """
    def __init__(self, kind: ErrorKind, *, retryable: bool = False):
        """初始化受控错误类别与重试标记，不保留供应商异常正文。
        
        Args:
            kind (ErrorKind): 受控错误类别。
            retryable (bool): 可重试提示，不触发自动重试。
        
        Returns:
            None: 仅初始化内部状态，不触发模型或业务动作。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        self.kind = kind
        self.retryable = retryable
        super().__init__(f"Model request failed: {kind}")

    def as_dict(self):
        """返回供状态与用户摘要使用的结构化脱敏错误信息，不包含原始异常或推理字段。
        
        Args:
            无显式参数。
        
        Returns:
            dict[str, Any]: code/message/retryable等脱敏字段；策略拒绝额外带policy_reason。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        return {"code": self.kind, "message": str(self), "retryable": self.retryable}
