"""仅对审计私有快照提供四个受限读工具。"""

from runbox.domain import ToolSpec
from runbox.runtime.tools import TOOL_DESCRIPTIONS, ToolRegistry
from runbox.sandbox.executor import GetExecutionArgs
from runbox.workspace import files


def audit_registry(manifest):
    """独立构造最小工具表，不借用父工具或执行台账。

    Args:
        manifest: 已确认的生产者凭据。
    Returns:
        物理只读注册表。
    Raises:
        ValueError: 工具声明不一致。
    """
    registry = ToolRegistry(structured_hints=True)

    def receipt(args, context):
        """仅返回已绑定的脱敏生产者凭据。

        Args:
            args: 执行编号。
            context: 审计任务。
        Returns:
            绑定当前任务的清单。
        Raises:
            PermissionError: 非目标记录。
        """
        if args.run_id != manifest["run_id"] or context.task_id != manifest["task_id"]:
            raise PermissionError()
        return manifest

    def read(args, context):
        """限制行数和编码字节，禁止查询未注册的文件。

        Args:
            args: 切片请求。
            context: 私有快照。
        Returns:
            非空文本片段。
        Raises:
            ToolFailure: 范围或内容无效。
        """
        end = min(args.end_line or args.start_line + 99, args.start_line + 99)
        result = files.read_file(args.model_copy(update={"end_line": end}), context)
        text = result["content"]
        if not text.strip() or len(text.encode()) > 12000:
            raise files.ToolFailure("invalid_range", "请选更小的非空行段")
        return result

    def search(args, context):
        """对快照检索施加更小命中上限。

        Args:
            args: 检索参数。
            context: 私有快照。
        Returns:
            有限命中列表。
        Raises:
            OSError: 私有文件不可读。
        """
        return files.search_files(args.model_copy(update={"max_hits": min(6, args.max_hits)}), context)

    for name, schema, handler in (
        ("list_files", files.ListFilesArgs, files.list_files),
        ("read_file", files.ReadFileArgs, read),
        ("search_files", files.SearchFilesArgs, search),
        ("get_execution", GetExecutionArgs, receipt),
    ):
        registry.register(ToolSpec(name=name, description=TOOL_DESCRIPTIONS[name],
                                   parameters=schema.model_json_schema()), schema, handler)
    return registry
