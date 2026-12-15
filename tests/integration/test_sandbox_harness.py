"""七工具装配、模型有界恢复与图状态持久化的集成测试。"""
import json
import pytest
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from runbox.config import RunboxConfig
from runbox.llm import ModelError, PaidCallGate, atomic_message_groups
from runbox.runtime import build_loop, initial_state, run_loop
from runbox.runtime.tools import workspace_sandbox_registry
from tests.harness_support import context, adapter, execute, reply

@pytest.mark.parametrize("kind",["rate_limit","timeout","network","unknown"])
def test_transient_model_retries_are_limited(tmp_path,kind):
    """验证瞬态重试次数上限。

    Args:
        tmp_path: 独立临时目录。
        kind: 模拟错误类别。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    state,client=execute(tmp_path,[ModelError(kind,retryable=True),ModelError(kind,retryable=True),reply()])
    assert state["status"]=="completed" and len(client.requests)==3
    assert [e["attempt"] for e in state["events"] if e["kind"]=="model_retry"]==[1,2]
    state,client=execute(tmp_path,[ModelError(kind,retryable=True)]*4)
    assert state["status"]=="model_error" and len(client.requests)==3

@pytest.mark.parametrize("mode",["length","bad_json"])
def test_one_format_correction_before_any_tool(tmp_path,mode):
    """验证错误协议只纠偏一次。

    Args:
        tmp_path: 独立临时目录。
        mode: 异常模式。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    first=reply("write_file",{"path":"must-not-exist","content":"bad"},reason="length") if mode=="length" else reply("write_file")
    if mode=="bad_json": first["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]='{"path":'
    state,client=execute(tmp_path,[first,reply()])
    assert state["status"]=="completed" and len(client.requests)==2 and not (tmp_path/"must-not-exist").exists()
    assert len([e for e in state["events"] if e["kind"]=="format_correction"])==1
    state,client=execute(tmp_path,[first,first,reply()])
    assert state["status"] in {"truncated","model_error"} and len(client.requests)==2

def test_auth_cancel_and_model_budget_stop_retries(tmp_path):
    """核验认证、取消与预算均能停止重试。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    state,client=execute(tmp_path,[ModelError("auth"),reply()])
    assert state["status"]=="model_error" and len(client.requests)==1
    ctx=context(tmp_path).model_copy(update={"max_model_calls":1})
    model,client=adapter([ModelError("timeout",retryable=True),reply()])
    with SqliteSaver.from_conn_string(str(tmp_path/"budget.sqlite")) as saver:
        state=run_loop(build_loop(model,workspace_sandbox_registry(),ctx,saver,sleep=lambda _:None),initial_state("x",ctx),"budget")
    assert len(client.requests)==1
    ctx=context(tmp_path)
    model,client=adapter([ModelError("timeout",retryable=True),reply()])
    def cancel(delay):
        """在退避期间注入取消。

        Args:
            delay: 模拟退避时长。
        Returns:
            无。
        Raises:
            无: 只设置取消标记。
        """
        object.__setattr__(ctx,"cancelled",True)
    with SqliteSaver.from_conn_string(str(tmp_path/"cancel.sqlite")) as saver:
        state=run_loop(build_loop(model,workspace_sandbox_registry(),ctx,saver,sleep=cancel),initial_state("x",ctx),"cancel")
    assert state["last_error"]["code"]=="cancelled" and len(client.requests)==1

def test_repeat_and_same_error_fuses(tmp_path):
    """验证重复调用与同错熔断。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    same=reply("read_file",{"path":"missing"})
    state,client=execute(tmp_path,[same,same,same,reply()])
    assert state["status"]=="model_error" and state["last_error"]["code"]=="loop_detected"
    assert len(client.requests)==3
    atomic_message_groups(state["messages"])
    responses=[reply("read_file",{"path":f"missing{i}"},cid=str(i)) for i in range(3)]
    state,_=execute(tmp_path,responses+[reply()])
    assert state["last_error"]["code"]=="loop_detected"

def test_seven_tools_and_sqlite_new_connection_restore(tmp_path):
    """重连检查点并核验七项工具。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    registry=workspace_sandbox_registry()
    assert len(registry.schemas())==7 and registry.schemas()==workspace_sandbox_registry().schemas()
    ctx=context(tmp_path); model,client=adapter([reply("write_file",{"path":"a","content":"x"}),reply()])
    db=tmp_path/"restore.sqlite"
    with SqliteSaver.from_conn_string(str(db)) as saver:
        graph=build_loop(model,registry,ctx,saver,interrupt_after=["tool"])
        first=run_loop(graph,initial_state("write",ctx),"restore")
        assert first["messages"][-1].tool_call_id=="c"
    with SqliteSaver.from_conn_string(str(db)) as saver:
        graph=build_loop(model,registry,ctx,saver)
        restored=run_loop(graph,None,"restore")
    assert restored["status"]=="completed" and len(client.requests)==2
    assert (tmp_path/"a").read_text()=="x" and sum(e["kind"]=="tool" for e in restored["events"])==1
    assert restored["messages"][2].additional_kwargs["provider_state"]["reasoning_content"]=="synthetic-provider-state"

def test_paid_gate_configuration_keeps_default_and_allows_production_override():
    """核对成本门禁默认值与配置覆盖。

    Args:
        无。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    assert RunboxConfig().paid_gate_mode=="offpeak_only"
    assert RunboxConfig.from_mapping({"RUNBOX_PAID_GATE_MODE":"disabled"}).paid_gate_mode=="disabled"
    PaidCallGate(mode="disabled",clock=lambda: (_ for _ in ()).throw(AssertionError())).check()


def test_real_tool_output_offload_persisted_in_graph(tmp_path):
    """核验外置引用持久化。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    from runbox.context.engine import ContextEngine
    (tmp_path/"data.txt").write_text("row-data\n"*300)
    state,client=execute(tmp_path,[reply("read_file",{"path":"data.txt"}),reply()],engine=ContextEngine(offload_chars=500))
    assert state["status"]=="completed" and state["artifact_registry"]
    result=json.loads(next(m.content for m in state["messages"] if isinstance(m,ToolMessage)))
    ref=state["artifact_registry"][0]
    assert result["data"]["relative_path"]==ref["relative_path"] and (tmp_path/ref["relative_path"]).is_file()


def test_cli_attribution_offline_and_live_gate_blocks_before_secret_resolution(tmp_path,monkeypatch,capsys):
    """验证离线入口及真实入口前置门禁。

    Args:
        tmp_path: 独立临时目录。
        monkeypatch: 测试期替换夹具。
        capsys: 输出捕获夹具。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    from runbox.cli.main import main
    import runbox.llm
    from runbox.llm import PaidCallDenied
    from runbox.cli import attribution
    replies=tmp_path/"responses.json"
    replies.write_text(json.dumps([reply("write_file",{"path":"a.txt","content":"done"}),reply()]))
    assert main(["analyze","--workspace",str(tmp_path),"--responses",str(replies),"--prompt","write"])==0
    assert (tmp_path/"a.txt").read_text()=="done"
    class Block:
        """阻止进入真实配置加载的测试门禁。"""
        def check(self):
            """强制模拟高峰拒绝。

            Args:
                无。
            Returns:
                无。
            Raises:
                PaidCallDenied: 模拟高峰门禁。
            """
            raise PaidCallDenied("peak_window")
    monkeypatch.setattr(attribution,"PaidCallGate",Block)
    def forbidden():
        """监视不应发生的配置解析。

        Args:
            无。
        Returns:
            无。
        Raises:
            AssertionError: 错误进入秘密解析。
        """
        raise AssertionError("secret resolution must not occur")
    monkeypatch.setattr(runbox.llm,"resolve_secrets_path_from_env",forbidden)
    assert main(["analyze-live","--workspace",str(tmp_path/"fresh")])==2
    assert not (tmp_path/"fresh").exists()
