"""宿主注入的最小领域契约。上游负责身份/预算/权限来源，下游工具执行器和图负责使用；此处仅做字段/一致性校验，无存储、副作用或真实审批。"""
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

class DomainModel(BaseModel):
    """宿主领域模型共同校验基类。frozen仅禁止顶层字段重赋值，不承诺嵌套字典深度不可变。"""
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

class ToolSpec(DomainModel):
    """工具注册契约：声明与执行器分离，参数schema必须与绑定参数模型一致。
    
    Attributes:
        name (str): 工具/用例的受控名称。
        version (str): 工具契约版本，标识参数/结果语义。
        description (str): 人可读用途说明。
        parameters (dict[str, Any]): JSON Schema参数声明。
        permission (str): 执行权限标签；基础最小执行器默认仅允许 read_only。
        approval_policy (Literal['auto', 'require_approval']): auto或require_approval声明，不是模型可伪造的授权。
    """
    name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")
    version: str = "1"
    description: str
    parameters: dict[str, Any]
    permission: str = "read_only"
    approval_policy: Literal["auto", "require_approval"] = "auto"

class ToolResult(DomainModel):
    """按call_id配对的工具执行/拒绝结果。成功不可携带错误码，失败必须有受控错误码。
    
    Attributes:
        call_id (str): 原生工具调用ID，严格用于结果配对。
        ok (bool): 实际执行或拒绝的成功标记。
        data (dict[str, Any] | None): 结构化业务数据，不含秘密或原始供应商状态。
        error_code (str | None): 归一化失败类别。
        error_message (str | None): 受控失败说明。
        retryable (bool): 重试建议，不保证动作可安全重复。
    """
    call_id: str
    ok: bool
    data: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False

    @model_validator(mode="after")
    def consistent(self):
        """校验工具成功/失败状态与错误码的一致性。
        
        Args:
            无显式参数。
        
        Returns:
            ToolResult: 通过状态一致性校验的当前实例。
        
        Raises:
            ValueError: 成功携带错误码，或失败缺失错误码。
        """
        if self.ok and self.error_code is not None:
            raise ValueError("successful result cannot contain error")
        if not self.ok and not self.error_code:
            raise ValueError("failed result needs an error code")
        return self

class ExecutionContext(DomainModel):
    """宿主显式注入的任务边界。预算随图状态计数，approved 只是状态标记，不能代替宿主 HMAC 强审批授权。
    
    Attributes:
        task_id (str): 所属任务身份。
        trace_id (str): 可观测轨迹身份。
        workspace_root (Path): 宿主绝对工作区基准。
        deadline (datetime | None): 有时区截止时刻，None表示未设置。
        cancelled (bool): 宿主取消快照。
        approved (bool): 审批状态标记，不能替代HMAC或服务端验签。
        max_steps (int): 模型回合步数上限。
        max_model_calls (int): 共享模型调用数上限。
    """
    task_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    workspace_root: Path
    deadline: datetime | None = None
    cancelled: bool = False
    approved: bool = False
    max_steps: int = Field(default=8, ge=0, le=1000, strict=True)
    max_model_calls: int = Field(default=8, ge=0, le=1000, strict=True)

    @field_validator("workspace_root")
    @classmethod
    def absolute_root(cls, value):
        """要求宿主注入绝对工作区并解析真实路径；不自行选择运行目录。
        
        Args:
            value (Path): 宿主提供的工作区位置。
        
        Returns:
            Path: 已解析的宿主绝对工作区。
        
        Raises:
            ValueError: 工作区不是绝对路径；路径解析异常原样传播。
        """
        if not value.is_absolute():
            raise ValueError("workspace root must be absolute")
        return value.resolve()

    @field_validator("deadline")
    @classmethod
    def aware_deadline(cls, value):
        """拒绝无时区截止时间，避免本地时间与UTC混用造成预算失效。
        
        Args:
            value (datetime | None): 待校验的截止时间。
        
        Returns:
            datetime | None: 带时区的截止时间，或未设置。
        
        Raises:
            ValueError: 已设置deadline但不含时区。
        """
        if value is not None and value.tzinfo is None:
            raise ValueError("deadline must be timezone-aware")
        return value

class TaskRecord(DomainModel):
    """面向宿主与用户的最小任务投影，不是LangGraph检查点或数据库实现。
    
    Attributes:
        task_id (str): 所属任务身份。
        status (str): 可展示的受控状态。
        goal (str): 用户目标。
    """
    task_id: str
    status: str = "pending"
    goal: str

class EventRecord(DomainModel):
    """宿主可排序事件记录；sequence用于有序投影，data不得携带秘密或隐藏供应商状态。
    
    Attributes:
        task_id (str): 所属任务身份。
        trace_id (str): 可观测轨迹身份。
        sequence (int): 事件顺序号。
        kind (str): 事件分类。
        data (dict[str, Any]): 结构化业务数据，不含秘密或原始供应商状态。
    """
    task_id: str
    trace_id: str
    sequence: int = Field(ge=0)
    kind: str
    data: dict[str, Any] = Field(default_factory=dict)

class ArtifactRef(DomainModel):
    """外置产物引用与摘要契约；引用声明本身不执行路径授权或完整性核验。
    
    Attributes:
        artifact_id (str): 外置产物唯一身份。
        task_id (str): 所属任务身份。
        relative_path (str): 产物相对引用，不自动授予读取权限。
        media_type (str): 产物MIME类型。
        sha256 (str): 内容完整性摘要。
    """
    artifact_id: str
    task_id: str
    relative_path: str
    media_type: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
