"""模型协议与 SDK 边界的离线契约测试，不访问真实模型。"""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from runbox.config import RunboxConfig
from runbox.llm import (
    ModelError, ModelRequest, OpenAICompatibleAdapter, ProviderProfile, StopReason,
    atomic_message_groups, create_adapter, deepseek_non_thinking, deepseek_thinking,
)

def call(cid="c1", name="read_file", arguments='{"path":"input.txt"}'):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": arguments}}

def reply(content="ok", calls=None, reason="stop", **extra):
    return {"model": "offline-model", "choices": [{"message": {
        "content": content, "tool_calls": calls or [], **extra}, "finish_reason": reason}]}

class Client:
    def __init__(self, value):
        self.value, self.requests = value, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

def adapter(value, profile=deepseek_non_thinking):
    client = Client(value)
    return OpenAICompatibleAdapter(model_id="offline-model", profile=profile, client=client, offline=True), client

def request(messages=None):
    return ModelRequest(messages=tuple(messages or [HumanMessage(content="test")]))

def run(awaitable):
    return asyncio.run(awaitable)

def test_text_and_unavailable_usage():
    model, client = adapter(reply())
    turn = run(model.generate(request()))
    assert turn.assistant_text == "ok" and turn.stop_reason == StopReason.STOP
    assert turn.usage.cached_tokens is None and turn.usage.total_tokens is None
    payload = client.requests[0]
    assert payload["extra_body"] == {"thinking": {"type": "disabled"}}
    assert not {"temperature", "strict", "parallel_tool_calls"} & payload.keys()

@pytest.mark.parametrize("count", [1, 2])
def test_null_content_ordered_native_calls(count):
    model, _ = adapter(reply(None, [call(f"c{i}") for i in range(count)], "tool_calls"))
    turn = run(model.generate(request()))
    assert turn.assistant_text == ""
    assert [c.id for c in turn.tool_calls] == [f"c{i}" for i in range(count)]
    assert turn.tool_calls[0].arguments == {"path": "input.txt"}

@pytest.mark.parametrize("arguments", ['{"path":', '[]', 'null', '{"v":NaN}'])
def test_invalid_arguments_never_become_calls(arguments):
    model, _ = adapter(reply(None, [call(arguments=arguments)], "tool_calls"))
    with pytest.raises(ModelError, match="protocol_error"):
        run(model.generate(request()))

def test_duplicate_ids_and_stop_with_call_rejected():
    for value in [reply(None, [call(), call()], "tool_calls"), reply("text", [call()])]:
        model, _ = adapter(value)
        with pytest.raises(ModelError):
            run(model.generate(request()))

@pytest.mark.parametrize("reason", ["length", "content_filter", "future_reason"])
def test_non_executable_stop_reasons(reason):
    model, _ = adapter(reply(None, [call(arguments="{")], reason))
    turn = run(model.generate(request()))
    assert not turn.tool_calls
    assert turn.stop_reason != StopReason.STOP

def test_usage_and_provider_state_roundtrip():
    value = reply(None, [call()], "tool_calls", reasoning_content="opaque-state",
                  reasoning="opaque-extra", reasoning_details=[{"type": "opaque", "data": "x"}])
    value["usage"] = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15,
                      "prompt_tokens_details": {"cached_tokens": 7},
                      "completion_tokens_details": {"reasoning_tokens": 2}}
    model, client = adapter(value, deepseek_thinking)
    turn = run(model.generate(request()))
    assert turn.usage.cached_tokens == 7 and turn.usage.reasoning_tokens == 2
    assert "opaque-state" not in repr(turn.provider_state)
    ai = AIMessage(content="", tool_calls=[{"id":"c1", "name":"read_file", "args":{}}],
                   additional_kwargs={"provider_state": turn.provider_state.model_dump()})
    messages = [HumanMessage(content="test"), ai, ToolMessage(content="data", tool_call_id="c1")]
    client.value = reply()
    run(model.generate(request(messages)))
    encoded = client.requests[-1]["messages"][1]
    assert encoded["reasoning_content"] == "opaque-state"
    assert encoded["reasoning_details"] == [{"type": "opaque", "data": "x"}]
    assert encoded["reasoning"] == "opaque-extra"
    assert client.requests[-1]["messages"][2]["tool_call_id"] == "c1"

def test_deepseek_cache_hit_alias():
    value = reply()
    value["usage"] = {"prompt_cache_hit_tokens": 0}
    model, _ = adapter(value)
    assert run(model.generate(request())).usage.cached_tokens == 0

class Stream:
    def __init__(self, chunks, error=None):
        self.chunks, self.error, self.closed = chunks, error, False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.error:
            raise self.error

    async def close(self):
        self.closed = True

def chunk(delta=None, reason=None, usage=None):
    return {"choices": [{"delta": delta or {}, "finish_reason": reason}], "usage": usage}

def test_stream_fragment_assembly_and_usage():
    stream = Stream([
        chunk({"reasoning_content": "opaque-", "tool_calls": [
            {"index":0,"id":"c1","function":{"name":"read_file","arguments":'{"path":'}}]}),
        chunk({"reasoning_content":"state","tool_calls":[
            {"index":0,"function":{"arguments":'"input.txt"}'}}]}, "tool_calls"),
        {"choices": [], "usage": {"prompt_tokens_details": {"cached_tokens": 4}}},
    ])
    model, _ = adapter(stream)
    turn = run(model.stream_generate(request()))
    assert turn.tool_calls[0].arguments == {"path":"input.txt"}
    assert turn.provider_state.reasoning_content == "opaque-state"
    assert turn.usage.cached_tokens == 4 and stream.closed

@pytest.mark.parametrize("finish,arguments,expected", [
    (None, '{"path":', "protocol_error"),
    ("tool_calls", '{"path":', "protocol_error"),
    ("length", '{"path":', "length"),
])
def test_stream_interruption_and_truncation(finish, arguments, expected):
    stream = Stream([chunk({"tool_calls":[
        {"index":0,"id":"c1","function":{"name":"read_file","arguments":arguments}}]}, finish)])
    model, _ = adapter(stream)
    if expected == "length":
        turn = run(model.stream_generate(request()))
        assert turn.stop_reason == StopReason.LENGTH and not turn.tool_calls
    else:
        with pytest.raises(ModelError, match=expected):
            run(model.stream_generate(request()))
    assert stream.closed

def test_stream_transport_failure_closes_without_calls():
    stream = Stream([chunk({"content":"partial"})], ConnectionError("secret-provider-body"))
    model, _ = adapter(stream)
    with pytest.raises(ModelError, match="network") as caught:
        run(model.stream_generate(request()))
    assert "secret-provider-body" not in str(caught.value)
    assert stream.closed

def test_stream_two_call_indexes_and_identity_conflict():
    parts = [{"index":1,"id":"b","function":{"name":"read_file","arguments":'{"path":"b"}'}},
             {"index":0,"id":"a","function":{"name":"read_file","arguments":'{"path":"a"}'}}]
    model, _ = adapter(Stream([chunk({"tool_calls":parts}, "tool_calls")]))
    assert [c.id for c in run(model.stream_generate(request())).tool_calls] == ["a","b"]
    model, _ = adapter(Stream([chunk({"tool_calls":parts}),
                             chunk({"tool_calls":[{"index":0,"id":"other"}]}, "tool_calls")]))
    with pytest.raises(ModelError):
        run(model.stream_generate(request()))

class StatusError(Exception):
    def __init__(self, status, code=None):
        self.status_code, self.code = status, code
        super().__init__("secret-supplier-diagnostic")

@pytest.mark.parametrize("error,kind,retryable", [
    (StatusError(401), "auth", False), (StatusError(403), "auth", False),
    (StatusError(429), "rate_limit", True), (TimeoutError("private"), "timeout", True),
    (ConnectionError("private"), "network", True),
    (StatusError(400, "context_length_exceeded"), "context_overflow", False),
    (ValueError("private"), "protocol_error", False), (StatusError(502), "unknown", True),
])
def test_error_normalization_redacts_raw_supplier(error, kind, retryable):
    model, _ = adapter(error)
    with pytest.raises(ModelError) as caught:
        run(model.generate(request()))
    assert caught.value.kind == kind and caught.value.retryable == retryable
    assert "secret" not in str(caught.value) and "private" not in str(caught.value)

def test_atom_groups_reject_missing_or_duplicate_result():
    ai = AIMessage(content="", tool_calls=[{"id":"c1","name":"read_file","args":{}}])
    tool = ToolMessage(content="ok", tool_call_id="c1")
    assert len(atomic_message_groups([ai,tool])[0]) == 2
    for messages in ([ai], [tool], [ai,tool,tool],
                     [ai,ToolMessage(content="wrong",tool_call_id="x")]):
        with pytest.raises(ModelError):
            atomic_message_groups(messages)

def test_profile_and_explicit_factory(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unused-synthetic")
    with pytest.raises(ValueError):
        create_adapter(RunboxConfig(model_id="offline-model"))
    with pytest.raises(ValueError):
        create_adapter(RunboxConfig(), client=Client(reply()), offline=True)
    model = create_adapter(RunboxConfig(model_id="offline-model"), client=Client(reply()), offline=True)
    assert run(model.generate(request())).assistant_text == "ok"
    unsupported, _ = adapter(reply(), ProviderProfile(supports_tools=False))
    req = ModelRequest(messages=(HumanMessage(content="test"),), tools=({"type":"function"},))
    with pytest.raises(ModelError):
        run(unsupported.generate(req))

def test_stream_text_unknown_stop_and_missing_reasoning():
    model,_=adapter(Stream([chunk({"content":"hel"}),chunk({"content":"lo"},"stop")]))
    assert run(model.stream_generate(request())).assistant_text=="hello"
    model,_=adapter(reply(None,[call()],"tool_calls"),deepseek_thinking)
    with pytest.raises(ModelError):
        run(model.generate(request()))

def test_provider_identity_cannot_be_rebound():
    from runbox.llm import ProviderState
    model,_=adapter(reply())
    ai=AIMessage(content="text",additional_kwargs={"provider_state":
        ProviderState(provider="other",model_id="offline-model",reasoning_content="opaque").model_dump()})
    with pytest.raises(ModelError):
        run(model.generate(request([ai])))

def test_real_async_timeout_is_bounded():
    class Slow(Client):
        async def create(self, **kwargs):
            await asyncio.sleep(1)
    model=OpenAICompatibleAdapter(model_id="offline-model",profile=deepseek_non_thinking,
                                 client=Slow(None), offline=True)
    with pytest.raises(ModelError,match="timeout"):
        run(model.generate(ModelRequest(messages=(HumanMessage(content="test"),),
                                        timeout_seconds=0.001)))

def test_live_transport_gate_blocks_before_client_request():
    from datetime import datetime, timezone, timedelta
    from runbox.llm.paid_gate import PaidCallDenied, PaidCallGate
    clock=lambda: datetime(2026,12,10,9,0,tzinfo=timezone(timedelta(hours=8)))
    client=Client(reply())
    model=OpenAICompatibleAdapter(model_id="offline-model",profile=deepseek_non_thinking,
        client=client,paid_gate=PaidCallGate(clock=clock,is_workday=lambda day:True))
    with pytest.raises(PaidCallDenied):
        run(model.generate(request()))
    with pytest.raises(PaidCallDenied):
        run(model.stream_generate(request()))
    assert client.requests==[]

@pytest.mark.parametrize("hour,minute,blocked", [
    (8,59,False),(9,0,True),(11,59,True),(12,0,False),
    (13,59,False),(14,0,True),(17,59,True),(18,0,False),
])
def test_paid_gate_beijing_boundaries(hour,minute,blocked):
    from datetime import datetime,timezone
    from runbox.llm.paid_gate import BEIJING, PaidCallDenied, PaidCallGate
    local=datetime(2026,12,10,hour,minute,tzinfo=BEIJING)
    gate=PaidCallGate(clock=lambda:local.astimezone(timezone.utc),is_workday=lambda day:True)
    if blocked:
        with pytest.raises(PaidCallDenied):
            gate.check()
    else:
        gate.check()

def test_verified_non_workday_exemption_and_unknown_calendar_fail_closed():
    from datetime import datetime
    from runbox.llm.paid_gate import BEIJING,PaidCallDenied,PaidCallGate
    clock=lambda:datetime(2026,12,10,10,0,tzinfo=BEIJING)
    PaidCallGate(clock=clock,is_workday=lambda day:False).check()
    with pytest.raises(PaidCallDenied,match="auth"):
        PaidCallGate(clock=clock).check()


def test_client_factory_survives_multiple_event_loops():
    created_loops = []
    closed_count = 0

    class LoopBoundClient:
        def __init__(self):
            self._loop = asyncio.get_running_loop()
            created_loops.append(self._loop)
            self.chat = type("Chat", (), {"completions": type("Comp", (), {"create": self.create})()})()

        async def create(self, **kwargs):
            if asyncio.get_running_loop() is not self._loop or self._loop.is_closed():
                raise RuntimeError("Event loop is closed")
            return reply("loop-ok")

        async def close(self):
            nonlocal closed_count
            closed_count += 1

    model = OpenAICompatibleAdapter(
        model_id="offline-model",
        profile=deepseek_non_thinking,
        client_factory=LoopBoundClient,
        offline=True,
    )
    assert asyncio.run(model.generate(request())).assistant_text == "loop-ok"
    assert asyncio.run(model.generate(request())).assistant_text == "loop-ok"
    assert len(created_loops) == 2 and created_loops[0] is not created_loops[1]
    assert closed_count == 2
