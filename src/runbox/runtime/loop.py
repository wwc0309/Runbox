"""显式模型与工具 StateGraph，兼容基础最小循环入口并提供上下文预算与故障自愈。

适配器提供归一化模型回合；宿主管理的注册表、上下文与检查点
提供权限和持久化边界。恢复过程不得重复执行已提交的工具动作。
"""
import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any, Literal, TypedDict
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from runbox.domain import ExecutionContext, ToolResult
from runbox.llm import ModelError, ModelRequest, StopReason, ToolCall, Usage, atomic_message_groups
from .tools import context_error
from runbox.context.prompts import PROMPT_VERSION, SYSTEM_PREFIX
from runbox.context.boundaries import model_tool_result

class AgentLoopState(TypedDict):
    """LangGraph显式状态。messages保存原生调用/结果与provider_state；events只保存脱敏轨迹摘要，usage_summary跨检查点累计。
    
    Attributes:
        messages (list[BaseMessage]): LangGraph有序消息，调用/结果按ID完整保留。
        step_count (int): 已消耗模型回合数。
        model_call_count (int): 已发起模型调用数。
        max_steps (int): 模型回合步数上限。
        status (Literal['running', 'completed', 'budget_exhausted', 'model_error', 'truncated']): 可展示的受控状态。
        final_answer (str): 正常完成后可交付的文本。
        last_error (dict[str, Any] | None): 最近结构化错误，不能含原始密钥或正文。
        usage_summary (dict[str, int | None]): 跨回合已知用量累计，未知字段保持None。
        events (list[dict[str, Any]]): 脱敏工具/模型事件摘要。
        artifact_registry (list[dict]): 序列化的 ArtifactRef 产物引用记录。
        context_archive (list[BaseMessage]): 私有检查点中移出的完整原子消息组，包含供应商回传状态。
        last_signature (str): 上一次工具名称与规范化参数摘要的组合标识。
        repeat_count (int): 连续相同工具调用的次数。
        last_tool_error (str): 上一次结构化工具错误类别。
        error_count (int): 连续同类工具错误的次数。
    """
    messages: list[BaseMessage]
    step_count: int
    model_call_count: int
    max_steps: int
    status: Literal["draft", "running", "completed", "budget_exhausted", "model_error", "truncated"]
    final_answer: str
    last_error: dict[str, Any] | None
    usage_summary: dict[str, int | None]
    events: list[dict[str, Any]]
    artifact_registry: list[dict[str, Any]]
    context_archive: list[BaseMessage]
    last_signature: str
    repeat_count: int
    last_tool_error: str
    error_count: int

def initial_state(prompt: str, context: ExecutionContext, session_context_summary=None):
    """以用户目标和宿主预算构造一项新任务的初始图状态，不发起模型调用。
    
    Args:
        session_context_summary: 可选的会话摘要，按外部材料隔离。
        prompt (str): 本次用户目标文本，不包含API密钥。
        context (ExecutionContext): 宿主注入的工作区、任务标识、截止/取消和预算。
    
    Returns:
        AgentLoopState: 含初始HumanMessage、零计数、running状态和空摘要的字典。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    from runbox.context.boundaries import wrap_untrusted
    if session_context_summary:
        prompt = wrap_untrusted(session_context_summary[:4000], "session") + "\n" + prompt
    return AgentLoopState(messages=[HumanMessage(content=prompt)], step_count=0,
                          model_call_count=0, max_steps=context.max_steps, status="running",
                          final_answer="", last_error=None, usage_summary={}, events=[{"kind":"prompt_config", "prompt_version":PROMPT_VERSION}], artifact_registry=[], context_archive=[],
                          last_signature="", repeat_count=0, last_tool_error="", error_count=0)

def accumulate_usage(summary, usage):
    """按回合累计已知用量；任一回合缺失的字段保持未知，避免用0冒充观测。
    
    Args:
        summary (dict[str, int | None]): 历史累计用量，不在原地修改。
        usage (Usage): 当前回合可选观测。
    
    Returns:
        dict[str, int | None]: 新累计快照，不修改输入summary；未知值保持None。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    result = dict(summary)
    for key, value in usage.model_dump().items():
        if key not in result:
            result[key] = value
        elif result[key] is None or value is None:
            result[key] = None
        else:
            result[key] += value
    return result

def loop_nodes(adapter, registry, context, context_engine=None, sleep=time.sleep,
               repeat_limit=3, *, draft=False):
    """复用带预算与纠偏的节点；draft=True 时将最终完成权交由独立验证节点。

    Args:
        adapter: 显式模型适配器。
        registry: 受控工具目录。
        context: 宿主任务约束。
        context_engine: 可替换的压缩策略。
        sleep: 重试等待函数。
        repeat_limit: 连续同错上限。
        draft: 是否把完成权交给独立验证节点。
    Returns:
        tuple: 模型与工具节点函数。
    Raises:
        ValueError: 上下文策略配置非法。
    """
    from runbox.context.engine import ContextEngine
    engine = context_engine or (ContextEngine() if getattr(registry, "structured_hints", False) else None)

    def budget(state):
        """检查宿主与图状态中的模型预算，不消耗预算计数。

        Args:
            state (AgentLoopState): 包含已持久化计数的图状态。
        Returns:
            bool: 不允许再发起模型请求时返回 True。
        Raises:
            None: 仅执行数值比较，不主动抛出异常。
        """
        return (state["step_count"] >= min(state["max_steps"], context.max_steps)
                or state["model_call_count"] >= context.max_model_calls)

    def model_node(state):
        """对纯模型推理执行有界恢复，不重复执行已提交的工具动作。

        Args:
            state (AgentLoopState): 完整的检查点图状态。
        Returns:
            dict: 更新后的协议消息、私有归档与脱敏事件。
        Raises:
            None: 模型与协议异常转换为受控图状态。
        """
        if budget(state):
            return {"status": "budget_exhausted"}
        messages, events = list(state["messages"]), list(state["events"])
        archive = list(state.get("context_archive", []))
        if engine and (not messages or not isinstance(messages[0], SystemMessage)):
            messages.insert(0, SystemMessage(content=SYSTEM_PREFIX))
        if engine:
            messages, removed = engine.compress(messages, registry.schemas())
            if removed:
                archive.extend(removed)
                events.append({"kind": "proactive_compression", "removed_messages": len(removed)})
        calls, steps = state["model_call_count"], state["step_count"] + 1
        retries, corrections, overflows = 0, 0, 0
        usage = state["usage_summary"]
        terminal = "model_error"
        last = {"code": "unknown", "message": "模型运行失败，请检查模型错误类别与当前预算"}
        while True:
            blocked = context_error(context)
            if blocked:
                last = {"code": blocked}
                break
            if calls >= context.max_model_calls:
                terminal = "budget_exhausted"
                break
            calls += 1
            try:
                atomic_message_groups(messages)
                timeout = 30.0
                if context.deadline:
                    timeout = max(0.001, min(timeout, (context.deadline - datetime.now(timezone.utc)).total_seconds()))
                # 动态摘要只进入本次请求，不堆叠历史副本或拆散工具组。
                request_messages = messages
                if draft and state.get("working_memory"):
                    memory = json.dumps(state["working_memory"], ensure_ascii=False)
                    request_messages = [*messages, HumanMessage(content="[宿主当前状态摘要，勿原样照抄至最终回复] " + memory)]
                turn = asyncio.run(adapter.generate(ModelRequest(messages=tuple(request_messages), tools=registry.schemas(),
                                                                 timeout_seconds=timeout, max_tokens=8192 if engine else 1024)))
                usage = accumulate_usage(usage, turn.usage)
                if turn.stop_reason == StopReason.TOOL_CALLS and not turn.tool_calls:
                    raise ModelError("protocol_error")
                if turn.stop_reason == StopReason.STOP and turn.tool_calls:
                    raise ModelError("protocol_error")
                executable = turn.tool_calls if turn.stop_reason == StopReason.TOOL_CALLS else ()
                if len({call.id for call in executable}) != len(executable):
                    raise ModelError("protocol_error")
                message = AIMessage(content=turn.assistant_text,
                    tool_calls=[{"id": c.id, "name": c.name, "args": c.arguments, "type": "tool_call"} for c in executable],
                    additional_kwargs={"provider_state": turn.provider_state.model_dump()},
                    response_metadata={"model_id": turn.model_id, "raw_finish_reason": turn.raw_finish_reason,
                                       "usage": turn.usage.model_dump()})
                if engine and turn.stop_reason == StopReason.LENGTH and corrections < 1 and calls < context.max_model_calls:
                    # 原因：截断调用不能进入 tool_node，此时尚未执行任何写入。
                    archive.append(message)
                    messages.append(HumanMessage(content='{"hint":"上次输出因长度截断；请拆分脚本、缩短单次工具参数并返回完整 JSON，本回合尚未执行工具。"}'))
                    corrections += 1
                    events.append({"kind": "format_correction", "code": "length"})
                    terminal = "truncated"
                    continue
                messages.append(message)
                status = {StopReason.STOP: "draft" if draft else "completed", StopReason.LENGTH: "truncated",
                          StopReason.TOOL_CALLS: "running"}.get(turn.stop_reason, "model_error")
                return {"messages": messages, "step_count": steps, "model_call_count": calls,
                        "status": status, "last_error": None if status in ("completed", "running", "draft") else {"code": turn.stop_reason.value},
                        "final_answer": turn.assistant_text if status == "completed" else "",
                        "usage_summary": usage, "context_archive": archive,
                        "events": events + [{"kind": "model", "step": steps, "status": status, "prompt_version": PROMPT_VERSION}]}
            except ModelError as error:
                if hasattr(error, "usage"):
                    usage = accumulate_usage(usage, error.usage)
                last = error.as_dict()
                if engine and error.kind == "context_overflow" and overflows < 1:
                    compressed, removed = engine.compress(messages, registry.schemas(), aggressive=True)
                    if removed and calls < context.max_model_calls:
                        archive.extend(removed)
                        messages = compressed
                        overflows += 1
                        events.append({"kind": "reactive_overflow", "removed_messages": len(removed)})
                        continue
                elif engine and error.retryable and error.kind in {"rate_limit", "timeout", "network", "unknown"} and retries < 2 and calls < context.max_model_calls:
                    if context_error(context):
                        last = {"code": context_error(context)}
                        break
                    delay = 0.1 * (2 ** retries)
                    if context.deadline:
                        delay = min(delay, max(0, (context.deadline - datetime.now(timezone.utc)).total_seconds()))
                    sleep(delay)
                    retries += 1
                    events.append({"kind": "model_retry", "attempt": retries, "code": error.kind})
                    continue
                elif engine and error.kind == "protocol_error" and corrections < 1 and calls < context.max_model_calls:
                    messages.append(HumanMessage(content='{"hint":"工具参数 JSON 无效；请返回符合 Schema 的完整 JSON 对象，本回合尚未执行工具。"}'))
                    corrections += 1
                    events.append({"kind": "format_correction", "code": "protocol_error"})
                    continue
                break
            except Exception:
                break
        return {"messages": messages, "context_archive": archive, "step_count": steps,
                "model_call_count": calls, "status": terminal, "last_error": last, "usage_summary": usage,
                "events": events + [{"kind": "model_error", "code": last["code"]}]}

    def tool_node(state):
        """执行已获宿主准入的动作，配齐每个调用 ID 的结果并外置大输出。

        Args:
            state (AgentLoopState): 最后一条消息为模型工具调用的检查点状态。
        Returns:
            dict: 配对完整的工具回合，以及可持久化的熔断计数与产物状态。
        Raises:
            ModelError: 内部工具调用与结果配对不变量被破坏。
        """
        messages, events = list(state["messages"]), list(state["events"])
        artifacts = list(state.get("artifact_registry", []))
        signature, repeats = state.get("last_signature", ""), state.get("repeat_count", 0)
        last_error, error_count = state.get("last_tool_error", ""), state.get("error_count", 0)
        exhausted, fused = budget(state), False
        for raw in messages[-1].tool_calls:
            call = ToolCall(id=raw["id"], name=raw["name"], arguments=raw["args"], raw_arguments="")
            current = call.name + ":" + hashlib.sha256(json.dumps(call.arguments, sort_keys=True).encode()).hexdigest()
            repeats = repeats + 1 if current == signature else 1
            signature = current
            if engine and repeats >= repeat_limit:
                fused = True
            if exhausted or fused:
                code = "budget_exhausted" if exhausted else "loop_detected"
                result = ToolResult(call_id=call.id, ok=False, error_code=code,
                                    error_message="未执行新动作；hint: 请检查预算与先前错误，调整策略，停止重复调用")
            else:
                result = registry.execute(call, context)
            if not result.ok:
                error_count = error_count + 1 if result.error_code == last_error else 1
                last_error = result.error_code
                if engine and error_count >= repeat_limit:
                    fused = True
            else:
                last_error, error_count = "", 0
            if engine:
                try:
                    # 原因：转义后的边界标记同样占用上下文，须一并纳入外置阈值。
                    result, ref = engine.offload(model_tool_result(result, call.name), context)
                    if ref:
                        artifacts.append(ref.model_dump())
                except Exception:
                    result = ToolResult(call_id=call.id, ok=False, error_code="artifact_error",
                                        error_message="hint: 请减小输出内容并检查工作区可用性，再读取已有产物")
            if result.data and result.data.get("log_relative_path"):
                from runbox.domain import ArtifactRef
                from runbox.workspace.files import safe_path, digest
                try:
                    path = result.data["log_relative_path"]
                    ref = ArtifactRef(artifact_id=call.id + "-log", task_id=context.task_id, relative_path=path,
                                      media_type="text/plain", sha256=digest(safe_path(context.workspace_root, path).read_bytes()))
                    artifacts.append(ref.model_dump())
                except OSError:
                    pass
            messages.append(ToolMessage(content=model_tool_result(result, call.name).model_dump_json(), tool_call_id=call.id,
                                        status="success" if result.ok else "error"))
            events.append({"kind": "tool", "call_id": call.id, "tool": call.name, "ok": result.ok,
                           "error_code": result.error_code})
        atomic_message_groups(messages)
        return {"messages": messages, "events": events, "artifact_registry": artifacts,
                "last_signature": signature, "repeat_count": repeats, "last_tool_error": last_error,
                "error_count": error_count, "last_error": {"code": "loop_detected"} if fused else state["last_error"],
                "status": "budget_exhausted" if exhausted else "model_error" if fused else "running"}

    return model_node, tool_node


def build_loop(adapter, registry, context: ExecutionContext, checkpointer, *, interrupt_after=None,
               context_engine=None, sleep=time.sleep, repeat_limit=3):
    """构造显式model/tool条件状态图并绑定宿主上下文及检查点；仅编译不执行任务。
    
    Args:
        adapter (ModelAdapter): 显式注入的异步模型边界，可能是真实或离线传输。
        registry (ToolRegistry): 统一工具声明和执行入口。
        context (ExecutionContext): 宿主注入的工作区、任务标识、截止/取消和预算。
        checkpointer (BaseCheckpointSaver): 宿主持有的检查点连接/实现；生命周期由宿主管理。
        context_engine (ContextEngine | None): 上下文预算策略；启用 structured_hints 的注册表可自动启用默认策略。
        sleep (Callable): 可注入的有界重试等待函数，便于测试免等待执行。
        repeat_limit (int): 相同调用或同类错误触发受控停机的连续次数阈值。
        interrupt_after (Sequence[str] | None): 供宿主/测试设置的静态断点节点。
    
    Returns:
        CompiledStateGraph: 绑定检查点与宿主上下文的可执行图，尚未开始运行。
    
    Raises:
        ValueError/Exception: 图拓扑、检查点参数或框架编译不合法。
    """
    model_node, tool_node = loop_nodes(adapter, registry, context, context_engine, sleep, repeat_limit)

    def route_after_model(state):
        """仅在running状态继续工具节点；终止、截断和错误直接路由到END。
        
        Args:
            state (AgentLoopState): 框架传入的当前完整状态，不允许None。
        
        Returns:
            str: running返回tool，否则返回LangGraph END标识。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        return "tool" if state["status"] == "running" else END

    graph = StateGraph(AgentLoopState)
    graph.add_node("model", model_node)
    graph.add_node("tool", tool_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", route_after_model, {"tool": "tool", END: END})
    graph.add_conditional_edges("tool", lambda s: "model" if s["status"] == "running" else END,
                                {"model": "model", END: END})
    return graph.compile(checkpointer=checkpointer, interrupt_after=interrupt_after)

def run_loop(graph, state, thread_id: str):
    # 框架递归保险丝独立于显式模型步数预算，其上限高于业务预算。
    """通过宿主提供的thread_id运行或续跑图；框架递归保险丝独立于模型预算。
    
    Args:
        graph (CompiledStateGraph): 已绑定检查点与节点的显式图。
        state (AgentLoopState | None): 当前状态；run_loop传None时按thread_id恢复继续。
        thread_id (str): 检查点持久化身份，不与其他任务复用。
    
    Returns:
        AgentLoopState: 当前运行结束或静态断点处的完整状态。
    
    Raises:
        Exception: LangGraph执行/递归守卫或检查点基础设施异常原样传播。
    """
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 2100}
    # 未装配保存器的纯内存图没有提交任务，不能让 LangGraph 等待不存在的写入。
    if not getattr(graph, "checkpointer", None):
        return graph.invoke(state, config)
    return graph.invoke(state, config, durability="sync")
