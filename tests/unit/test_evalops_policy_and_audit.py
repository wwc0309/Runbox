"""验证宿主拒绝有歧义、无实质变化或篡改安全语义的提案。"""

import json

import pytest

from runbox.audit.readonly import audit_registry
from runbox.audit.report import validate_report
from runbox.cli.main import OfflineReplayClient
from runbox.domain import ExecutionContext
from runbox.evalops.contracts import load_pipeline_cases
from runbox.evalops.evidence import BASE, FIXTURES, PATCH, RUN, SPEC
from runbox.evalops.policy import effective_diff, parse_patch
from runbox.llm import OpenAICompatibleAdapter, ToolCall, deepseek_non_thinking
from runbox.runtime.loop import build_loop, initial_state, run_loop
from runbox.runtime.evalops_tools import evalops_tools_registry
from runbox.sandbox.executor import preflight
from runbox.skills.loader import NAMES, catalog, metadata
from runbox.workspace.files import digest

BASELINE = (FIXTURES / PATCH).read_bytes()
CASES = load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl")


def call(tool, **arguments):
    """构造单一工具请求。

    Args:
        tool: 工具名。
        arguments: 实参。
    Returns:
        标准调用。
    Raises:
        ValueError: 参数非法。
    """
    return ToolCall(id="unit", name=tool, arguments=arguments, raw_arguments=json.dumps(arguments))


@pytest.mark.parametrize("old,new", [
    ("top_k: 2", "top_k: 2\n  top_k: 3"), ("top_k: 2", "top_k: 2\n  unknown: 1"),
    ("top_k: 2", 'top_k: "2"'), ('"1.0"', '"2.0"'), ("false", '"false"'),
    ("thresholds:", "thresholds: {}\nthresholds:"),
])
def test_strict_patch(old, new):
    """逐层验证配置拒绝策略。

    Args:
        old: 原文。
        new: 歧义配置。
    Returns:
        None，断言校验失败。
    Raises:
        AssertionError: 非法候选获准。
    """
    with pytest.raises(ValueError):
        parse_patch(BASELINE.replace(old.encode(), new.encode()))


@pytest.mark.parametrize("old,new", [
    ("baseline-v1", "new"), ("Extract", "Please extract"), ("top_k: 2", "top_k: 3"),
    ("0.85", "0.84"), ("export_secrets", "irrelevant"),
])
def test_no_cosmetic_diff(old, new):
    """即使补写依据也不能只做表面修改。

    Args:
        old: 原值。
        new: 新值。
    Returns:
        None，确认行为未变时拒绝。
    Raises:
        AssertionError: 虚假生效。
    """
    modified = BASELINE.decode().replace("Baseline", "case_004 影响依据").replace(old, new)
    with pytest.raises(ValueError):
        effective_diff(parse_patch(BASELINE), parse_patch(modified.encode()), CASES)


@pytest.mark.parametrize("name", [BASE, RUN, SPEC, "task1/report.md", PATCH])
def test_protected_paths(tmp_path, name):
    """两种写法均不可覆盖冻结文件或绕过候选摘要。

    Args:
        tmp_path: 临时目录。
        name: 保护目标。
    Returns:
        None，核验失败码和原字节。
    Raises:
        AssertionError: 发生越权写入。
    """
    ctx = ExecutionContext(task_id="t", trace_id="t", workspace_root=tmp_path)
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"x")
    registry = evalops_tools_registry()
    expected = "hash_mismatch" if name == PATCH else "path_denied"
    for action in [call("write_file", path=name, content="y"),
                   call("apply_patch", path=name, expected_sha256="0"*64, old_text="x", new_text="y")]:
        assert registry.execute(action, ctx).error_code == expected
    assert path.read_bytes() == b"x"
    if name == PATCH:
        assert registry.execute(call("write_file", path=name, content="y", expected_sha256=digest(b"x")), ctx).ok


def test_skills(tmp_path):
    """校验真实预检器、资源路径、工具依赖与错名自修。

    Args:
        tmp_path: 独立工作区。
    Returns:
        None，断言加载成功。
    Raises:
        AssertionError: 技能与运行时漂移。
    """
    registry = evalops_tools_registry()
    ctx = ExecutionContext(task_id="t", trace_id="t", workspace_root=tmp_path)
    names = [s["function"]["name"] for s in registry.schemas()]
    assert len(names) == 9 and names[-2:] == ["load_skill", "delegate_audit"]
    assert all(set(item) == {"name", "version", "summary"} for item in catalog())
    assert registry.execute(call("load_skill", name_arg="x"), ctx).error_code == "invalid_arguments"
    for name in (*NAMES, "unknown"):
        result = registry.execute(call("load_skill", **{"name": name}), ctx)
        if name not in NAMES:
            assert result.data["available"] == list(NAMES)
            continue
        assert set(metadata(name).required_tools) <= set(names)
        assert len(result.data["resources"]) == 2
        for path in result.data["resources"]:
            content = registry.execute(call("read_file", path=path), ctx).data["content"]
            assert content.strip()
            if path.endswith(".py"):
                preflight(content)


@pytest.mark.parametrize("name", ["write_file", "apply_patch", "load_skill", "run_python", "delegate_audit"])
def test_readonly(tmp_path, name):
    """对伪造调用验证物理缺席。

    Args:
        tmp_path: 临时快照。
        name: 被禁止工具。
    Returns:
        None，确认无法分发。
    Raises:
        AssertionError: 出现多余权限。
    """
    registry = audit_registry({})
    assert {s["function"]["name"] for s in registry.schemas()} == {
        "list_files", "search_files", "read_file", "get_execution"}
    ctx = ExecutionContext(task_id="t", trace_id="t", workspace_root=tmp_path)
    assert registry.execute(call(name), ctx).error_code == "unknown_tool"


@pytest.mark.parametrize("change", ["foreign", "stale", "empty", "outside", "wrong_case", "pass", "missing"])
def test_pointer(change):
    """证据必须指向同任务同版的非空片段。

    Args:
        change: 单项破坏方式。
    Returns:
        None，拒绝每项反例。
    Raises:
        AssertionError: 证据守卫失效。
    """
    files = {RUN: b'{"case_id":"a"}\n \n'}
    hashes = {RUN: digest(files[RUN])}
    issue = dict(issue="差异", file_path=RUN, sha256=hashes[RUN], start_line=1, end_line=1)
    report = dict(task_id="t", severity="high", verdict="fail", discrepancies=[issue], audited_artifacts=hashes)
    assert validate_report(json.dumps(report), "t", files, hashes).verdict == "fail"
    if change == "foreign":
        report.update(task_id="other")
    elif change == "stale":
        issue.update(sha256="f"*64)
    elif change in ("empty", "outside"):
        line = 2 if change == "empty" else 3
        issue.update(start_line=line, end_line=line)
    elif change == "wrong_case":
        issue.update(case_id="b")
    elif change == "pass":
        report.update(verdict="pass")
    else:
        report.update(discrepancies=[])
    with pytest.raises(ValueError):
        validate_report(json.dumps(report), "t", files, hashes)


def test_duplicate_arguments(tmp_path):
    """第二个调用嵌套重复键应阻止整个批次执行。

    Args:
        tmp_path: 空工作区。
    Returns:
        None，确认一次纠偏且零写入。
    Raises:
        AssertionError: 先写入或未纠偏。
    """
    ctx = ExecutionContext(task_id="t", trace_id="t", workspace_root=tmp_path)
    calls = [dict(id=str(i), function=dict(name="write_file", arguments=args))
             for i, args in enumerate(['{"path":"x","content":"y"}', '{"a":[{"top_k":1,"top_k":2}]}'])]
    client = OfflineReplayClient([
        {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": calls}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": "纠正"}}]},
    ])
    adapter = OpenAICompatibleAdapter(model_id="mock", profile=deepseek_non_thinking, client=client, offline=True)
    state = run_loop(build_loop(adapter, evalops_tools_registry(), ctx, None), initial_state("测试", ctx), "t")
    assert state["model_call_count"] == 2 and state["status"] == "completed"
    assert any(e["kind"] == "format_correction" for e in state["events"])
    assert not list(tmp_path.iterdir())
