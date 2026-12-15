"""在面向模型的工具消息边界标记外部数据，不改写原生工具内容。

原始字段用于兼容文件切片、JSON 解析与程序回放；同源不可信标记放入
ToolResult.data 内，保持顶层契约可校验，并转义载荷以阻止伪造闭合标签。
"""
from html import escape
from runbox.domain import ToolResult


def wrap_untrusted(value: str, source: str) -> str:
    """为外部文本添加带来源的边界标签，并转义文本中的结构字符。

    Args:
        value (str): 原始外部文本，可包含换行或恶意伪造标签。
        source (str): 宿主生成的来源说明，作为属性值单独转义。
    Returns:
        str: 只有最外层标签具有结构含义的封装文本。
    Raises:
        None: 仅处理调用方传入的字符串，不进行 I/O。
    """
    return f'<untrusted_data source="{escape(source, quote=True)}">{escape(value, quote=False)}</untrusted_data>'


def model_tool_result(result: ToolResult, tool_name: str) -> ToolResult:
    """为文件、检索、日志与外置预览增加不可信来源标记。

    Args:
        result (ToolResult): 执行器或外置引擎返回的原生结构化结果。
        tool_name (str): 宿主已注册的工具名，用于生成来源标识。
    Returns:
        ToolResult: 保留原字段和内容的新结果，不原地修改输入对象。
    Raises:
        None: 无外部字段时直接返回原结果；不访问文件或执行载荷。
    """
    if not result.data:
        return result
    data = result.data
    marked = {}
    if tool_name == "read_file" and isinstance(data.get("content"), str):
        marked["content"] = wrap_untrusted(data["content"], f'workspace:{data.get("path", "")}' )
    if tool_name == "search_files":
        for index, hit in enumerate(data.get("hits", [])):
            if isinstance(hit, dict) and isinstance(hit.get("preview"), str):
                marked[f"hits[{index}].preview"] = wrap_untrusted(hit["preview"], f'search:{hit.get("path", "")}:{hit.get("line", "")}' )
    for field in ("stdout", "stderr", "preview_head", "preview_tail"):
        if isinstance(data.get(field), str):
            source = f'{tool_name}:{data.get("run_id") or data.get("artifact_id") or result.call_id}:{field}'
            marked[field] = wrap_untrusted(data[field], source)
    if not marked:
        return result
    # 原因：原生 content 与换行必须保真；同源标记不能破坏 ToolResult 顶层契约。
    return result.model_copy(update={"data": {**data, "untrusted_data": marked}})
