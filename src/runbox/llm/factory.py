"""显式配置到适配器的装配边界。只接收RunboxConfig/profile/传输注入；真实连接池由client_factory按每次请求所在事件循环创建，不在模块导入或工厂装配时发请求。"""
from openai import AsyncOpenAI
from runbox.config import RunboxConfig
from .openai_compatible import OpenAICompatibleAdapter
from .paid_gate import PaidCallGate
from .profiles import deepseek_non_thinking, deepseek_thinking

def create_adapter(config: RunboxConfig, *, profile=None, client=None, offline=False, paid_gate=None):
    """使用显式配置和能力表装配适配器；真实SDK通过工厂在请求所在事件循环创建。
    
    Args:
        config (RunboxConfig): 调用者显式构造的配置，秘密仅留内存。
        profile (ProviderProfile | None): 显式能力表；None时按配置模式选择。
        client (object | None): 调用方持有的异步SDK/离线传输；适配器不接管其生命周期。
        offline (bool): 显式离线标记，不得用于伪装真实SDK。
        paid_gate (PaidCallGate | None): 真实请求逐次门禁，None采用默认守卫。
    
    Returns:
        OpenAICompatibleAdapter: 按显式模型配置和传输所有权构造的适配器，不在工厂内调用API。
    
    Raises:
        ValueError: 配置/能力表冲突、缺少模型/密钥，或离线模式没有显式传输。
        Exception: SDK客户端工厂构造失败由请求边界归一化。
    """
    paid_gate = paid_gate or PaidCallGate(mode=config.paid_gate_mode)
    selected = profile or (deepseek_thinking if config.thinking_mode == "enabled"
                           else deepseek_non_thinking)
    if selected.thinking_mode != config.thinking_mode:
        raise ValueError("profile/config thinking modes differ")
    if not config.model_id:
        raise ValueError("explicit verified model_id required")
    if client is None:
        if offline:
            raise ValueError("offline mode requires an injected transport")
        if config.deepseek_api_key is None:
            raise ValueError("explicit API key required")
        api_key = config.deepseek_api_key.get_secret_value()
        base_url = config.deepseek_base_url
        return OpenAICompatibleAdapter(
            model_id=config.model_id,
            profile=selected,
            # 原因：延迟工厂不复用上个asyncio.run已经关闭的事件循环连接池。
            client_factory=lambda: AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0),
            offline=offline,
            paid_gate=paid_gate,
        )
    return OpenAICompatibleAdapter(model_id=config.model_id, profile=selected, client=client,
                                   offline=offline, paid_gate=paid_gate)
