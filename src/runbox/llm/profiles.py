"""供应商能力白名单与DeepSeek模式预设。配置显式声明工具/流式/回传需求；不猜测实际model_id，不把兼容格式当作真实接口已验证。"""
from typing import Literal
from pydantic import BaseModel, ConfigDict

class ProviderProfile(BaseModel):
    """模型能力与参数映射白名单。未声明能力不得靠统一参数猜测；模型ID由显式配置提供。
    
    Attributes:
        provider (str): 供应商身份绑定。
        supports_tools (bool): 是否允许请求原生工具声明。
        supports_tool_choice (bool): 是否允许发送工具选择策略。
        supports_streaming (bool): 是否允许使用流式生成入口。
        thinking_mode (Literal['disabled', 'enabled']): 显式enabled/disabled模式参数。
        requires_reasoning_content (bool): 工具回合是否必须含可回传的reasoning_content。
        passthrough_fields (tuple[str, ...]): 允许保存和回传的供应商扩展状态字段白名单。
    """
    model_config = ConfigDict(frozen=True, extra="forbid")
    provider: str = "deepseek"
    supports_tools: bool = True
    supports_tool_choice: bool = True
    supports_streaming: bool = True
    thinking_mode: Literal["disabled", "enabled"] = "disabled"
    requires_reasoning_content: bool = False
    passthrough_fields: tuple[str, ...] = ("reasoning", "reasoning_details")

deepseek_non_thinking = ProviderProfile()
deepseek_thinking = ProviderProfile(thinking_mode="enabled", requires_reasoning_content=True)
