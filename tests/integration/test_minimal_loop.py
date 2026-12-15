"""显式图、工具与 SQLite 持久化的确定性离线集成契约测试。"""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from runbox.domain import ExecutionContext, ToolSpec
from runbox.llm import ModelError, OpenAICompatibleAdapter, atomic_message_groups, deepseek_non_thinking
from runbox.runtime import (ReadFileArgs, ToolRegistry, build_loop, initial_state,
                            read_file, read_file_registry, run_loop)

def call(cid="c1", **arguments):
    return {"id":cid,"type":"function","function":{"name":"read_file",
            "arguments":json.dumps(arguments or {"path":"input.txt"})}}

def reply(calls=None, reason=None, content=None, cached=2):
    return {"model":"offline-model", "usage":{"prompt_tokens":10,"completion_tokens":2,
            "total_tokens":12, "prompt_tokens_details":{"cached_tokens":cached}},
            "choices":[{"message":{"content":content, "tool_calls":calls or [],
                                   "reasoning_content":"opaque-checkpoint-state"},
                        "finish_reason":reason or ("tool_calls" if calls else "stop")}]}

class Transport:
    def __init__(self, replies):
        self.replies, self.requests = iter(replies), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
    async def create(self, **kwargs):
        self.requests.append(kwargs)
        value = next(self.replies)
        if isinstance(value, Exception):
            raise value
        return value

def setup(tmp_path, replies, **limits):
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    (workspace/"input.txt").write_text("first\nsecond\nthird\n",encoding="utf-8",newline="\n")
    context = ExecutionContext(task_id="t1",trace_id="trace1",workspace_root=workspace,**limits)
    client = Transport(replies)
    adapter = OpenAICompatibleAdapter(model_id="offline-model",profile=deepseek_non_thinking,
                                      client=client, offline=True)
    return context, client, adapter

def execute(tmp_path, replies, registry=None, **limits):
    context, client, adapter = setup(tmp_path,replies,**limits)
    with SqliteSaver.from_conn_string(str(tmp_path/"state.sqlite")) as saver:
        graph=build_loop(adapter, registry or read_file_registry(), context, saver)
        state=run_loop(graph, initial_state("read input",context), "t1")
    return state, client

def tools(state):
    return [json.loads(m.content) for m in state["messages"] if isinstance(m,ToolMessage)]

def test_direct_answer(tmp_path):
    state, client=execute(tmp_path,[reply(content="done")])
    assert state["status"]=="completed" and state["final_answer"]=="done"
    assert state["step_count"]==1 and state["usage_summary"]["cached_tokens"]==2

@pytest.mark.parametrize("rounds", [1,2])
def test_read_file_single_and_continuous_rounds(tmp_path,rounds):
    responses=[reply([call(f"c{i}",path="input.txt",start_line=2,end_line=2)]) for i in range(rounds)]
    state, client=execute(tmp_path,responses+[reply(content="done")])
    assert state["status"]=="completed"
    assert len(tools(state))==rounds
    assert all(result["data"]["content"]=="second\n" for result in tools(state))
    assert all(result["data"]["total_lines"]==3 for result in tools(state))
    assert state["usage_summary"]["cached_tokens"]==2*(rounds+1)
    assert client.requests[-1]["messages"][-1]["tool_call_id"]==f"c{rounds-1}"
    assert client.requests[-1]["messages"][1]["reasoning_content"]=="opaque-checkpoint-state"

def test_multi_tool_round_pairs_all_ids(tmp_path):
    state,_=execute(tmp_path,[reply([call("a"),call("b")]),reply(content="done")])
    assert [r["call_id"] for r in tools(state)]==["a","b"]
    assert len(atomic_message_groups(state["messages"])[1])==3

@pytest.mark.parametrize("arguments,expected", [
    ({"path":"../outside.txt"}, "path_denied"),
    ({"path":"input.txt","start_line":0}, "invalid_arguments"),
    ({"path":"input.txt","start_line":True}, "invalid_arguments"),
    ({"path":"input.txt","start_line":3,"end_line":1}, "invalid_arguments"),
    ({"path":"missing.txt"}, "not_found"),
    ({"path":"C:/Windows/win.ini"}, "path_denied"),
])
def test_rejected_arguments_return_safe_results_and_continue(tmp_path,arguments,expected):
    state,_=execute(tmp_path,[reply([call(**arguments)]),reply(content="handled")])
    assert state["status"]=="completed" and state["final_answer"]=="handled"
    assert tools(state)[0]["error_code"]==expected and not tools(state)[0]["ok"]

def test_unknown_tool_never_dispatched(tmp_path):
    raw=call()
    raw["function"]["name"]="not_registered"
    state,_=execute(tmp_path,[reply([raw]),reply(content="handled")])
    assert tools(state)[0]["error_code"]=="unknown_tool"

def test_registry_duplicate_schema_and_permission_guards(tmp_path):
    hits=[]
    registry=ToolRegistry()
    spec=ToolSpec(name="read_file",description="test",parameters=ReadFileArgs.model_json_schema(),
                  permission="write")
    registry.register(spec,ReadFileArgs,lambda *args:hits.append(True))
    with pytest.raises(ValueError):
        registry.register(spec,ReadFileArgs,read_file)
    state,_=execute(tmp_path,[reply([call()]),reply(content="handled")],registry)
    assert tools(state)[0]["error_code"]=="permission_denied" and not hits

def test_length_and_model_error_never_execute(tmp_path):
    for name, value, status in [
        ("length",reply([call()],reason="length"),"truncated"),
        ("error",ModelError("timeout",retryable=True),"model_error"),
    ]:
        folder=tmp_path/name
        folder.mkdir()
        state,_=execute(folder,[value])
        assert state["status"]==status and not tools(state)
        assert not any(isinstance(m,AIMessage) and m.tool_calls for m in state["messages"])

@pytest.mark.parametrize("steps,model_calls,expected_calls", [(0,8,0),(8,0,0),(1,8,1),(8,1,1)])
def test_budgets_block_model_or_tool_and_close_round(tmp_path,steps,model_calls,expected_calls):
    hits=[]
    registry=ToolRegistry()
    registry.register(ToolSpec(name="read_file",description="test",
        parameters=ReadFileArgs.model_json_schema()),ReadFileArgs,
        lambda *args: hits.append(True) or {"value":"unexpected"})
    state,client=execute(tmp_path,[reply([call()])],registry,
                         max_steps=steps,max_model_calls=model_calls)
    assert state["status"]=="budget_exhausted" and not hits
    assert len(client.requests)==expected_calls
    atomic_message_groups(state["messages"])
    if expected_calls:
        assert tools(state)[0]["error_code"]=="budget_exhausted"

@pytest.mark.parametrize("cancelled,deadline", [
    (True,None), (False,datetime.now(timezone.utc)-timedelta(seconds=1)),
])
def test_context_cancel_and_deadline_stop_before_model(tmp_path,cancelled,deadline):
    state,client=execute(tmp_path,[],cancelled=cancelled,deadline=deadline)
    assert state["status"]=="model_error" and not client.requests

def test_real_symlink_escape(tmp_path):
    context,_,_=setup(tmp_path,[])
    outside=tmp_path/"outside.txt"
    outside.write_text("outside-secret",encoding="utf-8")
    link=context.workspace_root/"escape"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("host does not permit non-admin file symlinks")
    from runbox.llm import ToolCall
    result=read_file_registry().execute(ToolCall(id="c",name="read_file",
        arguments={"path":"escape"},raw_arguments="{}"),context)
    assert result.error_code=="path_denied" and result.data is None

def test_sqlite_new_connection_restores_complete_round_and_usage(tmp_path):
    context,client,adapter=setup(tmp_path,[reply([call()]),reply(content="done",cached=5)])
    database=tmp_path/"restore.sqlite"
    with SqliteSaver.from_conn_string(str(database)) as saver:
        graph=build_loop(adapter,read_file_registry(),context,saver,interrupt_after=["tool"])
        partial=run_loop(graph,initial_state("read",context),"restore")
        assert partial["usage_summary"]["cached_tokens"]==2
        assert graph.get_state({"configurable":{"thread_id":"restore"}}).next==("model",)
    with SqliteSaver.from_conn_string(str(database)) as saver:
        graph=build_loop(adapter,read_file_registry(),context,saver)
        restored=graph.get_state({"configurable":{"thread_id":"restore"}}).values
        groups=atomic_message_groups(restored["messages"])
        assert groups[1][0].additional_kwargs["provider_state"]["reasoning_content"]=="opaque-checkpoint-state"
        assert groups[1][1].tool_call_id=="c1"
        final=run_loop(graph,None,"restore")
        assert final["status"]=="completed" and final["usage_summary"]["cached_tokens"]==7
        assert [r["call_id"] for r in tools(final)]==["c1"]
    # 另启独立 Python 进程读取持久化消息，核验调用身份与供应商状态可恢复。
    code = """import json,sys
from langgraph.checkpoint.sqlite import SqliteSaver
with SqliteSaver.from_conn_string(sys.argv[1]) as saver:
    item=saver.get_tuple({"configurable":{"thread_id":"restore"}})
    state=item.checkpoint["channel_values"]
    messages=state["messages"]
    print(json.dumps({"cached":state["usage_summary"]["cached_tokens"],
        "ids":[m.tool_call_id for m in messages if m.type=="tool"],
        "provider":messages[1].additional_kwargs["provider_state"]["reasoning_content"]}))
"""
    child=subprocess.run([sys.executable,"-B","-X","utf8","-c",code,str(database)],
                         capture_output=True,text=True,check=True)
    assert json.loads(child.stdout)=={"cached":7,"ids":["c1"],"provider":"opaque-checkpoint-state"}

def test_cli_explicit_offline_read(tmp_path):
    workspace=tmp_path/"workspace"
    workspace.mkdir()
    (workspace/"input.txt").write_text("example",encoding="utf-8")
    responses=tmp_path/"responses.json"
    responses.write_text(json.dumps([reply([call()]),reply(content="done")]),encoding="utf-8")
    child=subprocess.run([sys.executable,"-B","-m","runbox.cli","run",
        "--workspace",str(workspace),"--responses",str(responses),"--prompt","read input"],
        capture_output=True,text=True,env={
            "SystemRoot":os.environ.get("SystemRoot", r"C:\Windows"),
            "PYTHONPATH":str(Path(__file__).resolve().parents[2]/"src"),
            "PYTHONDONTWRITEBYTECODE":"1", "LANGSMITH_TRACING":"false",
            "LANGCHAIN_TRACING_V2":"false"})
    # 测试环境显式指定源码路径，以验证 src 目录布局下的 CLI 运行方式。
    assert child.returncode==0,child.stderr
    summary=json.loads(child.stdout)
    assert summary["status"]=="completed" and summary["tool_events"]==1
    assert "opaque-checkpoint-state" not in child.stdout

def test_read_file_preserves_crlf_and_limits(tmp_path):
    context,_,_=setup(tmp_path,[])
    (context.workspace_root/"crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    assert read_file(ReadFileArgs(path="crlf.txt",start_line=2,end_line=2), context)["content"]=="two\r\n"
    (context.workspace_root/"oversized.txt").write_bytes(b"x"*1_048_577)
    from runbox.llm import ToolCall
    result=read_file_registry().execute(ToolCall(id="limit",name="read_file",
        arguments={"path":"oversized.txt"},raw_arguments="{}"),context)
    assert result.error_code=="invalid_file"
