"""协议消息的原子回合分组。上游提供有序LangGraph消息，下游裁剪/请求编码复用；assistant工具请求与所有匹配ToolMessage不可拆组，否则恢复/供应商回填会失去调用ID对应关系。"""
from langchain_core.messages import AIMessage, ToolMessage
from .types import ModelError

def atomic_message_groups(messages):
    """将assistant工具请求与全部匹配结果作为不可分割组；拒绝遗漏、重复或孤立结果。
    
    Args:
        messages (Sequence[BaseMessage]): 原生调用及匹配结果完整的有序消息。
    
    Returns:
        list[tuple[BaseMessage, ...]]: 有序原子消息组，工具组包含一次请求与全部结果。
    
    Raises:
        ModelError: 调用ID重复/缺失，结果遗漏/重复，或出现孤立ToolMessage。
    """
    groups, index = [], 0
    while index < len(messages):
        message = messages[index]
        if isinstance(message, ToolMessage):
            raise ModelError("protocol_error")
        group = [message]
        index += 1
        if isinstance(message, AIMessage) and message.tool_calls:
            ids = [c["id"] for c in message.tool_calls]
            if len(set(ids)) != len(ids) or not all(ids):
                raise ModelError("protocol_error")
            # 原因：不能拆组：每个工具结果都必须匹配本次assistant调用ID，才可安全重发或恢复。
            remaining = set(ids)
            for _ in ids:
                if index >= len(messages) or not isinstance(messages[index], ToolMessage):
                    raise ModelError("protocol_error")
                tool = messages[index]
                if tool.tool_call_id not in remaining:
                    raise ModelError("protocol_error")
                remaining.remove(tool.tool_call_id)
                group.append(tool)
                index += 1
        groups.append(tuple(group))
    return groups
