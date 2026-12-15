"""runtime包的公开导出边界。这里只重导出已实现契约/函数，不在包导入时自动运行任务；具体输入输出和异常在定义模块说明。"""
from .loop import AgentLoopState, build_loop, initial_state, run_loop
from .tools import ReadFileArgs, ToolRegistry, read_file, read_file_registry, workspace_sandbox_registry

__all__ = ["AgentLoopState", "build_loop", "initial_state", "run_loop", "ReadFileArgs",
           "ToolRegistry", "read_file", "read_file_registry", "workspace_sandbox_registry",
           "evalops_tools_registry", "interactive_registry"]


def __getattr__(name):
    """延迟导出依赖证据核验器的装配函数，避免 CLI 反向导入产生环。

    Args:
        name: 请求的公开符号。
    Returns:
        对应的工具注册表工厂。
    Raises:
        AttributeError: 请求了未导出的名称。
    """
    if name == "evalops_tools_registry":
        from .evalops_tools import evalops_tools_registry
        return evalops_tools_registry
    if name == "interactive_registry":
        from .human import interactive_registry
        return interactive_registry
    raise AttributeError(name)
