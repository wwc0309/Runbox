"""domain包的公开导出边界。这里只重导出已实现契约/函数，不在包导入时自动运行任务；具体输入输出和异常在定义模块说明。"""
from .models import ArtifactRef, EventRecord, ExecutionContext, TaskRecord, ToolResult, ToolSpec

__all__ = ["ArtifactRef", "EventRecord", "ExecutionContext", "TaskRecord", "ToolResult", "ToolSpec"]
