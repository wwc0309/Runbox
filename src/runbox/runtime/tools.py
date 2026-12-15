"""统一工具执行守卫，以及最小只读与工作区沙箱工具装配入口。

只读或受控文件写入、脚本执行权限由宿主选择；工具参数
不能自行授予审批，应用层路径限制也不等于操作系统隔离。
"""
from datetime import datetime, timezone
from typing import Callable
from pydantic import BaseModel, ValidationError
from runbox.domain import ExecutionContext, ToolResult, ToolSpec
from runbox.workspace.files import ToolFailure

TOOL_DESCRIPTIONS = {
    "list_files": "列出工作区内安全目录与文件；任务开始或路径不明时先用；限制深度与条目数，不跟随越界软链接。",
    "read_file": "读取 UTF-8 普通文件的有界行切片并返回最新 sha256；先用 list_files 定位，修改或核验前回读；保留换行，禁止越界和超限读取。",
    "search_files": "在工作区安全文本中按字面量检索并返回行号预览；用于定位后再 read_file 核对；扫描文件数、单文件字节与命中数均有限额，跳过二进制。",
    "write_file": "在受限工作区创建或覆写 UTF-8 普通文件并返回 sha256；覆写前先 read_file 核对，局部修改优先 apply_patch；禁止越界与超过写入上限。",
    "apply_patch": "基于预期文件 SHA-256 做局部精确替换；必须先通过 read_file 或 write_file 获取最新 sha256，并传入 expected_sha256；目标子串须唯一，摘要漂移时重新读取。",
    "run_python": "执行工作区脚本的不可变快照并返回 run_id、日志和产物引用；先 write_file 写好脚本并显式列出 input_paths；执行前 AST 预检，默认受限 Docker，禁止网络与越界副作用。",
    "get_execution": "按 run_id 查询当前任务执行台账、状态及日志指针；run_python 返回后用于排错或交付核验；只读查询，不启动或重复执行脚本，不访问其他任务记录。",
}

def context_error(context):
    """检查宿主取消标志及有时区截止时间；返回受控错误码，不执行动作。
    
    Args:
        context (ExecutionContext): 宿主注入的工作区、任务标识、截止/取消和预算。
    
    Returns:
        str | None: cancelled/deadline_exceeded受控码，未阻塞则为None。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    if context.cancelled:
        return "cancelled"
    if context.deadline and datetime.now(timezone.utc) >= context.deadline:
        return "deadline_exceeded"
    return None

class ToolRegistry:
    """统一工具声明与执行守卫，禁止将模型返回的名称直接反射为任意函数调用。

    Attributes:
        allowed_permissions (frozenset[str]): 宿主显式启用的权限标签集合。
        structured_hints (bool): 是否在图中启用上下文工程与故障恢复策略。
        _entries (dict): 已校验的工具声明、参数 Schema 与处理函数绑定表。
    """
    def __init__(self, *, allowed_permissions=("read_only",), structured_hints=False):
        """创建空工具绑定表，不自动注册或执行任何工具。
        
        Args:
            allowed_permissions (tuple[str, ...]): 宿主启用的受控权限档位。
            structured_hints (bool): 显式启用上下文与故障恢复图策略的标记。
        
        Returns:
            None: 仅初始化内部状态，不触发模型或业务动作。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        self._entries = {}
        self.allowed_permissions = frozenset(allowed_permissions)
        self.structured_hints = structured_hints

    def register(self, spec: ToolSpec, parameters: type[BaseModel], handler: Callable):
        """将工具声明、Pydantic参数模型与执行函数绑定；拒绝重名或schema不一致。
        
        Args:
            spec (ToolSpec): 工具名/版本/schema/权限/审批策略声明。
            parameters (type[BaseModel]): 与声明schema一致的参数校验模型。
            handler (Callable): 接收校验参数与上下文的自建处理器。
        
        Returns:
            None: 成功绑定注册项；不会执行处理器。
        
        Raises:
            ValueError: 工具名重复或声明schema与参数模型不一致。
        """
        if spec.name in self._entries:
            raise ValueError("tool already registered")
        if spec.parameters != parameters.model_json_schema():
            raise ValueError("tool schema must match parameter model")
        self._entries[spec.name] = (spec, parameters, handler)

    def schemas(self):
        """按注册顺序导出原生function tools声明，仅暴露工具名、用途和参数结构。
        
        Args:
            无显式参数。
        
        Returns:
            tuple[dict[str, Any], ...]: 按注册顺序导出的function工具声明。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        return tuple({"type": "function", "function": {
            "name": spec.name, "description": spec.description, "parameters": spec.parameters}}
                     for spec, _, _ in self._entries.values())

    def execute(self, call, context: ExecutionContext):
        """执行参数/权限/审批/截止守卫，将处理器结果或脱敏失败编码为ToolResult。
        
        Args:
            call (ToolCall): 带稳定调用ID、工具名和完整JSON对象参数的请求。
            context (ExecutionContext): 宿主注入的工作区、任务标识、截止/取消和预算。
        
        Returns:
            ToolResult: 当前调用ID对应的成功数据或脱敏拒绝/失败结构。
        
        Raises:
            None: 校验和处理器业务异常转换为ToolResult；宿主无效上下文等编程错误不在业务异常约定内。
        """
        def fail(code):
            """构造当前调用对应的结构化拒绝结果；不执行处理器，也不回显原始异常。
            
            Args:
                code (str): 受控工具拒绝错误码。
            
            Returns:
                ToolResult: 当前call.id配对的失败结果；不含真实处理器输出。
            
            Raises:
                None: 不主动抛出业务异常；调用方须满足本函数输入契约。
            """
            hints = {"path_denied":"仅使用工作区相对路径；禁止绝对路径、父级跳转、私有目录与越界软链接",
                     "not_found":"请先使用 list_files 查找已存在的文件，再按相对路径调用", "invalid_arguments":"请核对工具参数 Schema 与字段类型，使用完整且合法的 JSON 参数",
                     "invalid_file":"请选择 UTF-8 普通文件，并用 start_line/end_line 读取有界行切片", "io_error":"请检查文件权限与磁盘可用性，先用 list_files 核对路径再重试"}
            hint = hints.get(code, "请核对工具 Schema、宿主权限策略及剩余任务预算，不得绕过拦截")
            return ToolResult(call_id=call.id, ok=False, error_code=code,
                              error_message=f"工具请求被拒绝：{code}；hint: {hint}",
                              data={"hint":hint} if self.structured_hints else None)
        blocked = context_error(context)
        if blocked:
            return fail(blocked)
        entry = self._entries.get(call.name)
        if entry is None:
            return fail("unknown_tool")
        spec, parameters, handler = entry
        if spec.permission not in self.allowed_permissions:
            return fail("permission_denied")
        # 真实强审批令牌由宿主授权边界与独立验签控制，模型输出或布尔标记不能代替授权。
        if spec.approval_policy != "auto":
            return fail("approval_required")
        try:
            args = parameters.model_validate(call.arguments)
        except ValidationError:
            return fail("invalid_arguments")
        try:
            # 调用标识只由宿主传递，不允许模型参数覆盖恢复身份。
            if call.name == "run_python" and getattr(self, "track_actions", False):
                data = handler(args, context, action_id=call.id)
            else:
                data = handler(args, context)
            if isinstance(data, ToolResult):
                return data.model_copy(update={"call_id": call.id})
            return ToolResult(call_id=call.id, ok=True, data=data)
        except ToolFailure as error:
            return ToolResult(call_id=call.id, ok=False, error_code=error.code,
                              error_message=f"{error.code}；hint: {error.hint}", data={**error.data, "hint": error.hint})
        except PermissionError:
            return fail("path_denied")
        except FileNotFoundError:
            return fail("not_found")
        except (UnicodeError, ValueError):
            return fail("invalid_file")
        except OSError:
            return fail("io_error" if self.structured_hints else "tool_error")
        except Exception:
            return fail("tool_error")

from runbox.workspace.files import ReadFileArgs, read_file as workspace_read_file

def read_file(args: ReadFileArgs, context: ExecutionContext):
    """有界文件读取器的兼容包装，保留基础只读注册表的既有调用语义。

    Args:
        args (ReadFileArgs): 基础文件切片参数契约。
        context (ExecutionContext): 宿主注入的任务边界。
    Returns:
        dict: 统一读取器的结果，保留原有字段并附带当前 SHA-256 摘要。
    Raises:
        ValueError: 切片无效或超限时保留既有 invalid_file 错误映射。
        OSError/PermissionError: 文件与路径异常继续由注册表按既有规则映射。
    """
    try:
        return workspace_read_file(args, context)
    except ToolFailure:
        # 原因：基础只读调用者依赖 invalid_file 错误码；工作区工具另行提供精确中文提示。
        raise ValueError("invalid legacy file slice") from None

def read_file_registry():
    """创建只包含正式 read_file 工具的最小注册表，可沿统一契约按需扩充。
    
    Args:
        无显式参数。
    
    Returns:
        ToolRegistry: 仅注册read_file的最小正式工具表。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    registry = ToolRegistry()
    registry.register(ToolSpec(name="read_file", description=TOOL_DESCRIPTIONS["read_file"],
                               parameters=ReadFileArgs.model_json_schema()),
                      ReadFileArgs, read_file)
    return registry


def workspace_sandbox_registry(executor=None, *, workspace_api=None):
    """按宿主显式权限档位装配工作区五工具与沙箱两工具（共七工具）。

    Args:
        workspace_api: 可选受保护的工作区接口，默认保持七工具原行为。
        executor (SandboxExecutor | None): 宿主注入的执行器，默认采用受限 Docker。
    Returns:
        ToolRegistry: 包含五个工作区工具和两个执行工具，Schema 顺序固定。
    Raises:
        ValueError: 工具注册契约无效。
    """
    from runbox.workspace import files
    files = workspace_api or files
    from runbox.sandbox.executor import SandboxExecutor, RunPythonArgs, GetExecutionArgs
    executor = executor or SandboxExecutor()
    registry = ToolRegistry(allowed_permissions=("read_only", "workspace_write", "sandbox_exec"), structured_hints=True)
    entries = [
        ("list_files", files.ListFilesArgs, files.list_files, "read_only"),
        ("read_file", files.ReadFileArgs, files.read_file, "read_only"),
        ("search_files", files.SearchFilesArgs, files.search_files, "read_only"),
        ("write_file", files.WriteFileArgs, files.write_file, "workspace_write"),
        ("apply_patch", files.ApplyPatchArgs, files.apply_patch, "workspace_write"),
        ("run_python", RunPythonArgs, executor.run_python, "sandbox_exec"),
        ("get_execution", GetExecutionArgs, executor.get_execution, "read_only"),
    ]
    for name, parameters, handler, permission in entries:
        registry.register(ToolSpec(name=name, description=TOOL_DESCRIPTIONS[name],
                                  parameters=parameters.model_json_schema(), permission=permission), parameters, handler)
    return registry
