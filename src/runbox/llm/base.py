"""模型接口抽象层。宿主通过异步generate接收完整ModelTurn，供应商实现负责HTTP/状态编码，工具执行与业务批准不属于模型接口。"""
from abc import ABC, abstractmethod
from .types import ModelRequest, ModelTurn

class ModelAdapter(ABC):
    """异步模型回合接口；业务只依赖此契约，不访问SDK供应商JSON布局。"""
    @abstractmethod
    async def generate(self, request: ModelRequest) -> ModelTurn:
        """在时段门禁和超时约束内发起单回合请求，归一化响应并脱敏错误。
        
        Args:
            request (ModelRequest): 有序消息、工具声明、工具选择、输出预算与超时。
        
        Returns:
            ModelTurn: 完整非流式回合，或通过ModelError报告失败。
        
        Raises:
            ModelError: 门禁、网络、鉴权、限流、超时或响应协议失败。
            asyncio.CancelledError: 外部任务取消按异步取消语义传播。
        
        实现说明：
            返回完整的归一化模型回合，失败时抛出脱敏的 ModelError。
        """
