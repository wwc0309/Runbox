"""工具执行结果与模型请求之间的上下文预算及产物引用管理。

压缩仅以完整协议消息组为单位；运行时将移出的消息组保存在
私有检查点归档中，不将其正文写入公开事件日志。
"""
import json
from uuid import uuid4
from langchain_core.messages import HumanMessage, SystemMessage
from runbox.domain import ArtifactRef
from runbox.llm.messages import atomic_message_groups
from runbox.workspace.files import write_bytes

from .prompts import SYSTEM_PREFIX

class ContextEngine:
    """由宿主管理的上下文策略，不直接访问模型或网络。

    Attributes:
        budget_chars (int): 序列化请求的保守字符预算。
        offload_chars (int): 工具结果允许直接放入上下文的字符数上限。
    """
    def __init__(self, *, budget_chars=160000, offload_chars=12000):
        """绑定可确定复现的上下文策略阈值。

        Args:
            budget_chars (int): 消息与工具 Schema 合计的请求字符预算；160K 字符在混合中英文 JSON 下
                处于 128K 上下文安全水位内，避免长任务在 6–8 步后因过度压缩丢失已读证据与缓存前缀。
            offload_chars (int): 工具结果触发外置的字符阈值；12K 避免常规 10 条短轨迹被多余外置，同时保留大轨迹外置。
        Returns:
            None: 仅保存策略阈值，不执行文件或网络操作。
        Raises:
            ValueError: 任一阈值不是正数。
        """
        if budget_chars <= 0 or offload_chars <= 0:
            raise ValueError("positive context limits required")
        self.budget_chars, self.offload_chars = budget_chars, offload_chars

    def compress(self, messages, schemas=(), *, aggressive=False):
        """按时间顺序移除较早的非保护消息组，保留组中的消息对象原样不变。

        Args:
            messages (Sequence[BaseMessage]): 调用与结果配对完整的协议历史。
            schemas (tuple): 顺序稳定的工具 Schema 前缀，纳入预算估算。
            aggressive (bool): 为 True 时直接压缩至最小保护消息组底线。
        Returns:
            tuple: 保留的请求消息，以及供私有归档使用的已移出消息。
        Raises:
            ModelError: 工具调用与结果的协议配对无效。
        """
        groups = atomic_message_groups(messages)
        protected = {i for i, group in enumerate(groups) if isinstance(group[0], SystemMessage)}
        first_goal = next((i for i, group in enumerate(groups) if isinstance(group[0], HumanMessage)), None)
        if first_goal is not None:
            protected.add(first_goal)
        if groups:
            protected.add(len(groups)-1)
            # 修订提示依赖前一条审计回执，必须连同调用和结果一起保留。
            if len(groups) > 1 and groups[-1][0].additional_kwargs.get("retain_previous_group"):
                protected.add(len(groups)-2)
        kept, removed = list(range(len(groups))), []
        for i in range(len(groups)):
            current = [m for j in kept for m in groups[j]]
            estimate = len(json.dumps([m.model_dump(mode="json") for m in current], ensure_ascii=False)) + len(json.dumps(schemas))
            if not aggressive and estimate <= self.budget_chars:
                break
            if i not in protected:
                kept.remove(i)
                removed.extend(groups[i])
        retained = [m for j in kept for m in groups[j]]
        # 原因：不重建消息对象，确保 provider_state 与调用 ID 原样保全。
        atomic_message_groups(retained)
        return retained, removed

    def offload(self, result, context):
        """将超大工具结果外置为产物，并返回有界的摘要与引用消息。

        Args:
            result (ToolResult): 原始归一化工具结果。
            context (ExecutionContext): 宿主注入的任务身份与工作区边界。
        Returns:
            tuple[ToolResult, ArtifactRef | None]: 有界预览结果与可选的产物引用。
        Raises:
            OSError/ToolFailure: 产物写入失败，由运行时转换为结构化工具错误。
        """
        text = result.model_dump_json()
        if len(text) <= self.offload_chars:
            return result, None
        identity = uuid4().hex
        path = f"artifacts/{identity}.json"
        # 原因：按序拆成小块后，即使原 JSON 的单个字符串超过 read_file 的
        # 单次字节上限，模型仍可通过按行切片读取完整内容。
        serialized = json.dumps({"encoding":"tool_result_json_chunks", "chunks":[text[i:i+2000] for i in range(0,len(text),2000)]}, ensure_ascii=False, indent=2)
        receipt = write_bytes(context.workspace_root, path, serialized.encode("utf-8"))
        ref = ArtifactRef(artifact_id=identity, task_id=context.task_id, relative_path=path,
                          media_type="application/json", sha256=receipt["sha256"])
        data = {"summary": "工具结果已外置；请按 relative_path 使用 read_file 分片回读完整内容", "artifact_id": identity,
                "relative_path": path, "preview_head": text[:600], "preview_tail": text[-600:],
                "original_chars": len(text)}
        if result.data and "hint" in result.data:
            data["hint"] = result.data["hint"]
        return result.model_copy(update={"data": data}), ref
