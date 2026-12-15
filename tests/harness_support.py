"""显式离线回放辅助对象，仅模拟模型传输层。"""
import json
from types import SimpleNamespace
from langgraph.checkpoint.sqlite import SqliteSaver
from runbox.domain import ExecutionContext
from runbox.llm import OpenAICompatibleAdapter, deepseek_non_thinking
from runbox.runtime import build_loop, initial_state, run_loop
from runbox.runtime.tools import workspace_sandbox_registry
from runbox.sandbox.executor import SandboxExecutor


def reply(name=None, args=None, *, cid="c", text="done", reason=None):
    """构造离线响应。

    Args:
        name: 工具名称。
        args: 工具参数。
        cid: 调用标识。
        text: 回答正文。
        reason: 停止原因。
    Returns:
        离线响应字典。
    Raises:
        ValueError: 输入不符合协议。
    """
    calls = [{"id":cid,"type":"function","function":{"name":name,"arguments":json.dumps(args or {})}}] if name else []
    return {"model":"offline", "usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12,"prompt_cache_hit_tokens":5},
            "choices":[{"message":{"content":"" if name else text,"tool_calls":calls,"reasoning_content":"synthetic-provider-state"},
                        "finish_reason":reason or ("tool_calls" if name else "stop")}]}

class Replay:
    """仅模拟传输的有序响应源，保留请求以核验重试和调用身份。"""
    def __init__(self, responses):
        """保存显式响应序列与请求日志。

        Args:
            responses: 离线响应序列。
        Returns:
            无。
        Raises:
            TypeError: 响应不可迭代。
        """
        self.responses, self.requests = iter(responses), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
    async def create(self, **kwargs):
        """记录请求并消费下一条回放。

        Args:
            kwargs: 调用选项。
        Returns:
            下一条响应。
        Raises:
            Exception: 回放序列指定的异常。
        """
        self.requests.append(kwargs)
        value = next(self.responses)
        if isinstance(value, Exception):
            raise value
        return value(kwargs) if callable(value) else value

def context(root, **kwargs):
    """构造有界执行上下文。

    Args:
        root: 独立工作区。
        kwargs: 调用选项。
    Returns:
        执行上下文。
    Raises:
        ValueError: 输入不符合协议。
    """
    return ExecutionContext(task_id="s3", trace_id="s3", workspace_root=root, max_steps=30, max_model_calls=40, **kwargs)

def adapter(replies):
    """绑定离线适配器与回放客户端。

    Args:
        replies: 离线回放序列。
    Returns:
        适配器和观察客户端。
    Raises:
        ValueError: 输入不符合协议。
    """
    client = Replay(replies)
    return OpenAICompatibleAdapter(model_id="offline", profile=deepseek_non_thinking, client=client, offline=True), client

def execute(root, replies, *, engine=None, executor=None, state=None, **kwargs):
    """以临时检查点执行工具图。

    Args:
        root: 独立工作区。
        replies: 离线回放序列。
        engine: 可替换的上下文策略。
        executor: 受限执行器。
        state: 可选初始状态。
        kwargs: 调用选项。
    Returns:
        最终状态与客户端。
    Raises:
        ValueError: 输入不符合协议。
    """
    ctx = context(root)
    model, client = adapter(replies)
    with SqliteSaver.from_conn_string(str(root/"test.sqlite")) as saver:
        graph = build_loop(model, workspace_sandbox_registry(executor or SandboxExecutor(exec_mode="subprocess")), ctx, saver,
                           context_engine=engine, sleep=lambda delay: None, **kwargs)
        final = run_loop(graph, state or initial_state("analyze data", ctx), "s3")
    return final, client
