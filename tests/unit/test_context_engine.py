"""静态前缀、大结果外置、完整协议分组与上下文溢出恢复测试。"""
import json
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from runbox.context.engine import ContextEngine
from runbox.domain import ToolResult
from runbox.llm import ModelError, atomic_message_groups
from runbox.runtime import initial_state
from runbox.workspace.files import read_file, ReadFileArgs
from tests.harness_support import context, execute, reply


def history(root):
    """构造含完整工具组的长历史。

    Args:
        root: 独立工作区。
    Returns:
        测试状态。
    Raises:
        ValueError: 输入不符合协议。
    """
    state=initial_state("initial goal",context(root))
    state["messages"]=[SystemMessage(content="static"),HumanMessage(content="initial goal"),
        AIMessage(content="old"*1000),HumanMessage(content="old followup"),
        AIMessage(content="",tool_calls=[{"id":"keep","name":"read_file","args":{"path":"a"}}],additional_kwargs={"provider_state":{"provider":"deepseek","model_id":"offline","reasoning_content":"opaque"}}),
        ToolMessage(content="result",tool_call_id="keep")]
    return state

def test_compression_preserves_prefix_goal_complete_group_and_provider(tmp_path):
    """核对压缩后前缀、目标、工具组和推理字段。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    state=history(tmp_path)
    kept,removed=ContextEngine(budget_chars=100).compress(state["messages"],aggressive=True)
    assert removed and kept[:2]==state["messages"][:2] and kept[-2:]==state["messages"][-2:]
    assert kept[-2].additional_kwargs["provider_state"]["reasoning_content"]=="opaque"
    atomic_message_groups(kept)

def test_offload_pointer_can_be_read_and_ref_hash_matches(tmp_path):
    """回读外置内容并复核哈希。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    import hashlib
    original=ToolResult(call_id="c",ok=True,data={"rows":["row-"+str(i) for i in range(1000)]})
    small,ref=ContextEngine(offload_chars=500).offload(original,context(tmp_path))
    assert len(small.model_dump_json()) < len(original.model_dump_json())
    data=read_file(ReadFileArgs(path=ref.relative_path),context(tmp_path))
    assert json.loads("".join(json.loads(data["content"])["chunks"]))["data"]["rows"][-1]=="row-999"
    assert ref.sha256==hashlib.sha256((tmp_path/ref.relative_path).read_bytes()).hexdigest()

def test_first_overflow_retries_once_and_retains_archive(tmp_path):
    """核验首次溢出恢复与归档。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    state,client=execute(tmp_path,[ModelError("context_overflow"),reply()],state=history(tmp_path))
    assert state["status"]=="completed" and len(client.requests)==2
    assert any(e["kind"]=="reactive_overflow" for e in state["events"])
    assert state["context_archive"] and client.requests[0]["tools"]==client.requests[1]["tools"]

def test_overflow_floor_and_second_failure_stop(tmp_path):
    """核验不可缩减及第二次溢出终止。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    state,client=execute(tmp_path,[ModelError("context_overflow")])
    assert state["status"]=="model_error" and len(client.requests)==1
    state,client=execute(tmp_path,[ModelError("context_overflow"),ModelError("context_overflow")],state=history(tmp_path))
    assert state["status"]=="model_error" and len(client.requests)==2

def test_proactive_budget_compression(tmp_path):
    """核验预算触发主动压缩。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    state,client=execute(tmp_path,[reply()],state=history(tmp_path),engine=ContextEngine(budget_chars=1000))
    assert any(e["kind"]=="proactive_compression" for e in state["events"])
    assert client.requests[0]["messages"][0]["content"]=="static"


def test_single_huge_string_offload_is_slice_readable(tmp_path):
    """核验超长单字段仍可分片读取。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    original=ToolResult(call_id="c",ok=True,data={"stdout":"x"*100000})
    small,ref=ContextEngine(offload_chars=500).offload(original,context(tmp_path))
    first=read_file(ReadFileArgs(path=ref.relative_path,start_line=1,end_line=8),context(tmp_path))
    assert len(first["content"].encode()) < 65536 and first["total_lines"] > 8
