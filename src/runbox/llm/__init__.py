"""llm包的公开导出边界。这里只重导出已实现契约/函数，不在包导入时自动运行任务；具体输入输出和异常在定义模块说明。"""
from .base import ModelAdapter
from .factory import create_adapter
from .live_check import run_live_s2_06_from_config, run_s2_06_suite
from .messages import atomic_message_groups
from .openai_compatible import OpenAICompatibleAdapter
from .paid_gate import PaidCallDenied, PaidCallGate
from .profiles import ProviderProfile, deepseek_non_thinking, deepseek_thinking
from .secrets import (
    SecretLoadError,
    load_config_from_secrets_file,
    resolve_secrets_file,
    resolve_secrets_path_from_env,
)
from .types import ModelError, ModelRequest, ModelTurn, ProviderState, StopReason, ToolCall, Usage

__all__ = ["ModelAdapter", "create_adapter", "atomic_message_groups", "OpenAICompatibleAdapter",
           "PaidCallDenied", "PaidCallGate", "ProviderProfile", "deepseek_non_thinking",
           "deepseek_thinking", "SecretLoadError", "load_config_from_secrets_file",
           "resolve_secrets_file", "resolve_secrets_path_from_env",
           "run_live_s2_06_from_config", "run_s2_06_suite", "ModelError", "ModelRequest",
           "ModelTurn", "ProviderState", "StopReason", "ToolCall", "Usage"]
