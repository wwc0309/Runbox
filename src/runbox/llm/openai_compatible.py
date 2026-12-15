"""OpenAI兼容Chat Completions供应商边界。这里唯一解释choices布局，负责SDK对象、LangGraph消息及ProviderState的转换；先完整拼接/校验再暴露ToolCall，不执行业务工具。"""
import asyncio
from contextlib import asynccontextmanager
import json
from collections.abc import Mapping
from typing import Any
import openai
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import ValidationError
from .base import ModelAdapter
from .profiles import ProviderProfile
from .types import ModelError, ModelRequest, ModelTurn, ProviderState, StopReason, ToolCall, Usage

def plain(value):
    """将SDK模型转换为不含None的字典，隔离第三方对象与业务契约。
    
    Args:
        value (SDK模型 | Any): 待转换的供应商对象或已有字典。
    
    Returns:
        dict | Any: SDK对象的字典表示，或原输入值。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    return value

def classify(error):
    """将传输/解析异常映射为脱敏ModelError，不复制供应商正文、请求或密钥。
    
    Args:
        error (Exception): 待分类异常；原始正文不得记录。
    
    Returns:
        ModelError: 受控错误分类和retryable提示，不携带供应商原始正文。
    
    Raises:
        None: 不主动抛出业务异常；调用方须满足本函数输入契约。
    """
    if isinstance(error, ModelError):
        return error
    status = getattr(error, "status_code", None)
    code = getattr(error, "code", None)
    if status in (401, 403):
        return ModelError("auth")
    if status == 429:
        return ModelError("rate_limit", retryable=True)
    if isinstance(error, (TimeoutError, openai.APITimeoutError)):
        return ModelError("timeout", retryable=True)
    if isinstance(error, (ConnectionError, OSError, openai.APIConnectionError)):
        return ModelError("network", retryable=True)
    if code in ("context_length_exceeded", "context_window_exceeded"):
        return ModelError("context_overflow")
    if isinstance(error, (ValueError, KeyError, TypeError, IndexError, ValidationError)):
        return ModelError("protocol_error")
    return ModelError("unknown", retryable=bool(status and status >= 500))

def usage_from(value):
    """统一OpenAI与DeepSeek缓存统计字段；缺失用量保持None，0保留为已知观测。
    
    Args:
        value (dict | SDK模型 | None): 供应商用量对象。
    
    Returns:
        Usage: 可选输入/输出/总量、缓存命中及推理用量，缺失字段为None。
    
    Raises:
        pydantic.ValidationError/TypeError/AttributeError: 用量字段类型、范围或结构非法；由适配器上层归一化。
    """
    value = plain(value) or {}
    prompt = plain(value.get("prompt_tokens_details")) or {}
    completion = plain(value.get("completion_tokens_details")) or {}
    cached = prompt.get("cached_tokens")
    if cached is None:
        cached = value.get("prompt_cache_hit_tokens")
    return Usage(input_tokens=value.get("prompt_tokens"),
                 output_tokens=value.get("completion_tokens"), total_tokens=value.get("total_tokens"),
                 cached_tokens=cached, reasoning_tokens=completion.get("reasoning_tokens"))

def unique_pairs(pairs):
    """在对象折叠成字典前拒绝重复字段，嵌套对象同样生效。

    Args:
        pairs: JSON 解码器交付的有序键值对。
    Returns:
        dict: 无歧义的对象。
    Raises:
        ValueError: 同层出现重复键。
    """
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("对象含重复字段")
    return result


class OpenAICompatibleAdapter(ModelAdapter):
    """Chat Completions唯一供应商边界。负责消息/状态编码、完整调用解析与客户端生命周期，不执行业务工具。"""
    def __init__(self, *, model_id: str, profile: ProviderProfile, client=None,
                 client_factory=None, offline=False, paid_gate=None):
        """绑定显式模型、能力表、传输或客户端工厂及门禁；不发起HTTP。
        
        Args:
            model_id (str): 显式模型身份；不在这里猜测/切换。
            profile (ProviderProfile): 必须显式提供的供应商能力表。
            client (object | None): 调用方持有的异步SDK/离线传输；适配器不接管其生命周期。
            client_factory (Callable[[], object] | None): 每回合创建客户端的工厂；拥有的实例在同一事件循环关闭。
            offline (bool): 显式离线标记，不得用于伪装真实SDK。
            paid_gate (PaidCallGate | None): 真实请求逐次门禁，None采用默认守卫。
        
        Returns:
            None: 仅初始化内部状态，不触发模型或业务动作。
        
        Raises:
            ValueError: 模型ID缺失、传输和工厂均缺失，或把真实SDK标为离线。
        """
        if not model_id:
            raise ValueError("explicit model_id required")
        if client is None and client_factory is None:
            raise ValueError("client or client_factory required")
        from .paid_gate import PaidCallGate
        if offline and isinstance(client, openai.AsyncOpenAI):
            raise ValueError("real SDK client cannot be marked offline")
        self.model_id, self.profile, self._client = model_id, profile, client
        self._client_factory = client_factory
        self.offline = offline
        self._paid_gate = paid_gate or PaidCallGate()

    @asynccontextmanager
    async def _active_client(self):
        """提供本次模型回合的异步客户端；工厂创建的连接池在当前事件循环内关闭。
        
        Args:
            无显式参数。
        
        Returns:
            AsyncContextManager[object]: 当前回合客户端；工厂所有权客户端退出时关闭，注入客户端保持调用方所有权。
        
        Raises:
            Exception: 工厂创建或调用方上下文异常原样传播；关闭异常按现有实现吞掉。
        """
        if self._client is not None:
            yield self._client
            return
        # 原因：runtime同步节点每回合使用asyncio.run；连接池必须在同一事件循环内创建并关闭。
        client = self._client_factory()
        try:
            yield client
        finally:
            if hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass

    def encode_messages(self, messages):
        # 使用局部导入避免模块加载时形成循环依赖；原子消息组辅助函数位于 llm.messages。
        """校验完整原子工具回合，并编码LangGraph消息及供应商必须回传的状态。
        
        Args:
            messages (Sequence[BaseMessage]): 原生调用及匹配结果完整的有序消息。
        
        Returns:
            list[dict[str, Any]]: OpenAI兼容有序消息，含原生调用ID和允许回传的供应商字段。
        
        Raises:
            ModelError: 消息类型不支持、工具组不完整、供应商身份不一致或状态无效。
        """
        from .messages import atomic_message_groups
        atomic_message_groups(messages)
        output = []
        for message in messages:
            if isinstance(message, AIMessage):
                item = {"role": "assistant", "content": message.content}
                if message.tool_calls:
                    item["tool_calls"] = [
                        {"id": c["id"], "type": "function",
                         "function": {"name": c["name"],
                                      "arguments": json.dumps(c["args"], ensure_ascii=False, allow_nan=False)}}
                        for c in message.tool_calls]
                saved = message.additional_kwargs.get("provider_state")
                if saved is not None:
                    state = ProviderState.model_validate(saved)
                    if state.provider != self.profile.provider or state.model_id != self.model_id:
                        raise ModelError("protocol_error")
                    if state.reasoning_content is not None:
                        item["reasoning_content"] = state.reasoning_content
                    for key in self.profile.passthrough_fields:
                        if key in state.extra_state:
                            item[key] = state.extra_state[key]
                output.append(item)
            elif isinstance(message, ToolMessage):
                output.append({"role": "tool", "tool_call_id": message.tool_call_id,
                               "content": message.content})
            elif isinstance(message, (HumanMessage, SystemMessage)):
                output.append({"role": "user" if isinstance(message, HumanMessage) else "system",
                               "content": message.content})
            else:
                raise ModelError("protocol_error")
        return output

    def payload(self, request, *, stream=False):
        """按能力表构造Chat Completions请求；不盲发温度、strict或并行调用参数。
        
        Args:
            request (ModelRequest): 有序消息、工具声明、工具选择、输出预算与超时。
            stream (bool): 是否构造流式请求。
        
        Returns:
            dict[str, Any]: 模型ID、消息、工具、超时/输出预算及已声明能力参数。
        
        Raises:
            ModelError: profile不支持所请求能力，或消息编码违反协议。
        """
        if request.tools and not self.profile.supports_tools:
            raise ModelError("protocol_error")
        if request.tool_choice and (not request.tools or not self.profile.supports_tool_choice):
            raise ModelError("protocol_error")
        body = dict(model=self.model_id, messages=self.encode_messages(request.messages),
                    max_tokens=request.max_tokens, timeout=request.timeout_seconds, stream=stream)
        if request.tools:
            body["tools"] = list(request.tools)
        if request.tool_choice:
            body["tool_choice"] = request.tool_choice
        if self.profile.provider == "deepseek":
            body["extra_body"] = {"thinking": {"type": self.profile.thinking_mode}}
        return body

    def parse_response(self, response):
        """在唯一供应商边界解析响应，验证调用身份和完整JSON，归一化停止原因与用量。
        
        Args:
            response (dict | SDK响应): 供应商完整响应，仅适配器解释其布局。
        
        Returns:
            ModelTurn: 完整归一化回合；截断/拒绝/未知终止不含可执行调用。
        
        Raises:
            ModelError: choices结构、调用JSON/身份、类型或供应商状态违反协议。
        """
        try:
            response = plain(response)
            # 原因：choices布局属于供应商私有协议，业务/图只能看到ModelTurn，避免SDK格式渗透。
            choices = response["choices"]
            if len(choices) != 1:
                raise ModelError("protocol_error")
            choice = plain(choices[0])
            message = plain(choice["message"])
            raw_reason = choice.get("finish_reason")
            reason = {"stop": StopReason.STOP, "tool_calls": StopReason.TOOL_CALLS,
                      "length": StopReason.LENGTH, "content_filter": StopReason.REFUSAL}.get(
                          raw_reason, StopReason.UNKNOWN)
            if message.get("refusal"):
                reason = StopReason.REFUSAL
            text = message.get("content") or ""
            if not isinstance(text, str):
                raise ModelError("protocol_error")
            calls = []
            # 非工具调用的终止原因不得产生可执行工具指令。
            if reason == StopReason.TOOL_CALLS:
                seen = set()
                for raw in message.get("tool_calls") or []:
                    raw = plain(raw)
                    function = plain(raw["function"])
                    arguments = json.loads(function["arguments"], object_pairs_hook=unique_pairs,
                                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    if not isinstance(arguments, dict) or raw.get("type", "function") != "function":
                        raise ModelError("protocol_error")
                    call = ToolCall(id=raw["id"], name=function["name"], arguments=arguments,
                                    raw_arguments=function["arguments"])
                    if call.id in seen:
                        raise ModelError("protocol_error")
                    seen.add(call.id)
                    calls.append(call)
                if not calls:
                    raise ModelError("protocol_error")
            elif reason == StopReason.STOP and message.get("tool_calls"):
                raise ModelError("protocol_error")
            state = ProviderState(provider=self.profile.provider, model_id=self.model_id,
                                  reasoning_content=message.get("reasoning_content"),
                                  extra_state={k: message[k] for k in self.profile.passthrough_fields
                                               if k in message})
            if calls and self.profile.requires_reasoning_content and state.reasoning_content is None:
                raise ModelError("protocol_error")
            return ModelTurn(assistant_text=text, tool_calls=tuple(calls), stop_reason=reason,
                             raw_finish_reason=raw_reason, usage=usage_from(response.get("usage")),
                             model_id=response.get("model") or self.model_id, provider_state=state)
        except Exception as error:
            problem = classify(error)
            # 协议解析失败仍可能已经计费，仅从供应商信封取用量。
            if isinstance(response, Mapping):
                try:
                    problem.usage = usage_from(response.get("usage"))
                except (ValueError, TypeError, AttributeError):
                    pass
            raise problem from None

    async def generate(self, request):
        """在时段门禁和超时约束内发起单回合请求，归一化响应并脱敏错误。
        
        Args:
            request (ModelRequest): 有序消息、工具声明、工具选择、输出预算与超时。
        
        Returns:
            ModelTurn: 完整非流式回合，或通过ModelError报告失败。
        
        Raises:
            ModelError: 门禁、网络、鉴权、限流、超时或响应协议失败。
            asyncio.CancelledError: 外部任务取消按异步取消语义传播。
        """
        try:
            if not self.offline:
                self._paid_gate.check()
            async with asyncio.timeout(request.timeout_seconds):
                async with self._active_client() as client:
                    reply = await client.chat.completions.create(**self.payload(request))
            return self.parse_response(reply)
        except Exception as error:
            raise classify(error) from None

    async def stream_generate(self, request):
        """按索引/调用ID组装完整流式回合；断流、截断或非法JSON不生成可执行工具调用。
        
        Args:
            request (ModelRequest): 有序消息、工具声明、工具选择、输出预算与超时。
        
        Returns:
            ModelTurn: 流结束后一次性返回的完整回合；不会提前暴露半条调用。
        
        Raises:
            ModelError: 不支持流式、门禁拒绝、断流/超时、分片冲突或完整性失败。
            asyncio.CancelledError: 外部任务取消按异步取消语义传播。
        """
        if not self.profile.supports_streaming:
            raise ModelError("protocol_error")
        stream = None
        try:
            if not self.offline:
                self._paid_gate.check()
            async with asyncio.timeout(request.timeout_seconds):
                async with self._active_client() as client:
                    stream = await client.chat.completions.create(**self.payload(request, stream=True))
                    text, reasoning, calls, extras = "", "", {}, {}
                    reason_seen, model_id, usage = None, self.model_id, None
                    has_reasoning = False
                    async for chunk in stream:
                        chunk = plain(chunk)
                        model_id = chunk.get("model") or model_id
                        if chunk.get("usage") is not None:
                            usage = chunk["usage"]
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        if len(choices) != 1:
                            raise ModelError("protocol_error")
                        choice = plain(choices[0])
                        delta = plain(choice.get("delta")) or {}
                        if reason_seen is not None:
                            raise ModelError("protocol_error")
                        text += delta.get("content") or ""
                        if delta.get("refusal"):
                            extras["_refusal"] = delta["refusal"]
                        if "reasoning_content" in delta and delta["reasoning_content"] is not None:
                            has_reasoning = True
                            reasoning += delta["reasoning_content"]
                        for key in self.profile.passthrough_fields:
                            value = delta.get(key)
                            if value is not None:
                                if isinstance(value, (str, list)):
                                    extras[key] = extras.get(key, "" if isinstance(value, str) else []) + value
                                else:
                                    raise ModelError("protocol_error")
                        for part in delta.get("tool_calls") or []:
                            part = plain(part)
                            index = part["index"]
                            if not isinstance(index, int) or index < 0:
                                raise ModelError("protocol_error")
                            current = calls.setdefault(index, {"id": None, "type": "function",
                                                              "function": {"name": "", "arguments": ""}})
                            if part.get("id"):
                                if current["id"] not in (None, part["id"]):
                                    raise ModelError("protocol_error")
                                current["id"] = part["id"]
                            if part.get("type"):
                                current["type"] = part["type"]
                            fn = plain(part.get("function")) or {}
                            current["function"]["name"] += fn.get("name") or ""
                            current["function"]["arguments"] += fn.get("arguments") or ""
                        if choice.get("finish_reason") is not None:
                            reason_seen = choice["finish_reason"]
                    if reason_seen is None:
                        raise ModelError("protocol_error")
                    message = {"content": text, "tool_calls": [calls[i] for i in sorted(calls)]}
                    if has_reasoning:
                        message["reasoning_content"] = reasoning
                    if "_refusal" in extras:
                        message["refusal"] = extras.pop("_refusal")
                    message.update(extras)
                    return self.parse_response({"model": model_id, "usage": usage,
                                                "choices": [{"message": message, "finish_reason": reason_seen}]})
        except Exception as error:
            raise classify(error) from None
        finally:
            if stream is not None and hasattr(stream, "close"):
                try:
                    await stream.close()
                except Exception:
                    pass
