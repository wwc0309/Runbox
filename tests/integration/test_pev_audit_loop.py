"""在显式状态图、只读快照和真实 SQLite 连接间验证控制权。"""

import json
from datetime import datetime, timedelta, timezone

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from runbox.audit.delegate import audit_turn
from runbox.cli.audit import OfflineAuditor, OfflineAuthor, turn
from runbox.context.engine import ContextEngine
from runbox.context.working import initial_pev_state
from runbox.domain import ExecutionContext
from runbox.evalops.evidence import BASE, FIXTURES, PATCH, REPORT, RUN, SPEC, Evidence
from runbox.llm import ModelError, Usage, atomic_message_groups
from runbox.runtime.loop import run_loop
from runbox.context.prompts import AUDIT_REVISION_PROMPT
from runbox.runtime.pev import account, build_pev
from runbox.workspace.files import digest


class Script:
    """按序返回模拟回合或异常，保留实际请求供隔离检查。"""

    def __init__(self, *turns):
        """记录有界回放序列。

        Args:
            turns: 回合或异常。
        Returns:
            None，初始化观察列表。
        Raises:
            无: 不读取外部文件。
        """
        self.turns = iter(turns)
        self.requests = []

    async def generate(self, request):
        """模拟单次适配器尝试。

        Args:
            request: 模型请求。
        Returns:
            预设回合。
        Raises:
            ModelError: 模拟传输失败。
        """
        self.requests.append(request)
        response = next(self.turns)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def setup_task(tmp_path):
    """用明确标为模拟的生产者隔离控制流测试。

    Args:
        tmp_path: 独立目录。
    Returns:
        任务上下文与清单。
    Raises:
        OSError: 夹具不可用。
    """
    ctx = ExecutionContext(task_id="task", trace_id="parent", workspace_root=tmp_path / "work",
                           max_steps=30, max_model_calls=32)
    items = {k: (FIXTURES / k).read_bytes() for k in (RUN, SPEC)}
    items[BASE] = (FIXTURES / PATCH).read_bytes()
    items["task1/failure_distribution.png"] = b"mock"
    items["task1/report.md"] = ("甲" * 3000 + "\n").encode()
    manifest = Evidence("0"*32, tuple(items.items()), "mock", "mock").install(ctx)
    root = ctx.workspace_root
    (root / REPORT).write_text("全部失败都是检索失败", encoding="utf-8")
    return ctx, manifest


def execute(setup_task, author, auditor, **options):
    """运行一条独立测试图。

    Args:
        setup_task: 任务和清单。
        author: 主模型。
        auditor: 审计模型。
        options: 图参数。
    Returns:
        最终状态。
    Raises:
        ValueError: 装配错误。
    """
    ctx, manifest = setup_task
    graph = build_pev(author, auditor, ctx, None, **options)
    state = initial_pev_state("主线偏见标志", ctx, manifest)
    return run_loop(graph, state, "task")


def test_private_and_accounting(setup_task):
    """长结果和伪造调用不写主工作区，失败调用及纠偏用量仅入账一次。

    Args:
        setup_task: 模拟任务。
    Returns:
        None，核对前后清单与计量。
    Raises:
        AssertionError: 隔离或预算泄漏。
    """
    ctx, _ = setup_task
    root = ctx.workspace_root
    (root / "private.txt").write_text("主线偏见标志", encoding="utf-8")
    before = {p: digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
    retry = ModelError("timeout", retryable=True)
    retry.usage = Usage(total_tokens=3)
    read = turn(("read_file", {"path": "task1/report.md"}), ("write_file", {"path": "x", "content": "x"}))
    read = read.model_copy(update={"usage": Usage(total_tokens=7)})
    bad = turn(text="{}").model_copy(update={"usage": Usage(total_tokens=5)})
    auditor = Script(retry, read, bad, bad)
    author = Script(turn(("delegate_audit", {})).model_copy(update={"usage": Usage(total_tokens=1)}))
    state = execute(setup_task, author, auditor, interrupt_after=["audit"])
    receipt, = state["receipts"].values()
    assert receipt["report"]["verdict"] == "audit_unavailable"
    assert receipt["attempts"][1]["tools"][-1]["ok"] is False
    assert len(auditor.requests) == 4 and state["model_call_count"] == 5
    assert state["usage_summary"]["total_tokens"] == 21 and account(state, receipt) == {}
    assert all("主线偏见标志" not in str(r.messages) for r in auditor.requests)
    assert "untrusted_data" in auditor.requests[2].messages[-1].content
    assert len(auditor.requests[2].messages[-2].content) > 2900
    assert before == {p: digest(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("mode", ["cancel", "deadline", "reserve"])
def test_limits(setup_task, mode):
    """预算和取消条件在调用前检查。

    Args:
        setup_task: 模拟任务。
        mode: 拦截方式。
    Returns:
        None，审计模型零调用。
    Raises:
        AssertionError: 越过硬限额。
    """
    ctx, manifest = setup_task
    auditor = Script()
    if mode == "reserve":
        ctx = ctx.model_copy(update={"max_model_calls": 2})
        state = execute((ctx, manifest), Script(turn(("delegate_audit", {}))), auditor)
        assert state["status"] == "budget_exhausted"
    else:
        ctx = ctx.model_copy(update={"cancelled": mode == "cancel",
                                     "deadline": datetime.now(timezone.utc) - timedelta(seconds=1)
                                     if mode == "deadline" else None})
        assert audit_turn(auditor, ctx, manifest, "id", 4)["attempts"] == []
    assert not auditor.requests


def test_mixed(setup_task):
    """混批委派不可先执行写入。

    Args:
        setup_task: 模拟任务。
    Returns:
        None，确认原子拒绝。
    Raises:
        AssertionError: 存在副作用。
    """
    action = turn(("write_file", {"path": "x", "content": "x"}), ("delegate_audit", {}))
    state = execute(setup_task, Script(action), Script(), interrupt_after=["audit"])
    atomic_message_groups(state["messages"])
    assert not (setup_task[0].workspace_root / "x").exists() and not state["receipts"]


def test_alternating(setup_task):
    """交替修改两个版本并提前停止应有界终止。

    Args:
        setup_task: 模拟任务。
    Returns:
        None，验证第三次重复版本熔断。
    Raises:
        AssertionError: 无进展未停止。
    """
    turns = []
    for text in "ABABA":
        turns.extend([turn(("write_file", {"path": REPORT, "content": text})), turn(text="交付")])
    state = execute(setup_task, Script(*turns), Script())
    assert state["last_error"]["code"] == "no_progress" and state["revisions"] == 5
    assert not state["final_answer"]


def test_resume_and_revoke(setup_task, tmp_path):
    """强制压缩并跨连接恢复，改版必须撤销通过回执。

    Args:
        setup_task: 模拟任务。
        tmp_path: 检查点目录。
    Returns:
        None，验证版本一致和重审。
    Raises:
        AssertionError: 恢复丢账或错误放行。
    """
    ctx, manifest = setup_task
    db = str(tmp_path / "state.sqlite")
    config = {"configurable": {"thread_id": "task"}}
    with SqliteSaver.from_conn_string(db) as saver:
        graph = build_pev(OfflineAuthor(), OfflineAuditor(), ctx, saver,
                          engine=ContextEngine(budget_chars=100), interrupt_after=["audit"])
        fail = run_loop(graph, initial_pev_state(AUDIT_REVISION_PROMPT, ctx, manifest), "task")
        assert fail["audit_report"]["verdict"] == "fail"
        first = run_loop(graph, None, "task")
        assert first["audit_report"]["verdict"] == "pass"
        assert first["context_archive"] and first["revisions"] == 1
    with SqliteSaver.from_conn_string(db) as saver:
        change = turn(("apply_patch", dict(path=PATCH, expected_sha256=first["working_memory"]["artifacts"][PATCH],
                                           old_text="0.70", new_text="0.71")))
        graph = build_pev(Script(change, turn(text="直接交付")), Script(), ctx, saver, interrupt_after=["verify"])
        restored = graph.get_state(config).values
        for key in ("state_version", "plan", "working_memory", "receipts", "revisions", "model_call_count",
                    "usage_summary", "audit_report", "context_archive"):
            assert restored[key] == first[key]
        atomic_message_groups(restored["messages"])
        assert any("provider_state" in m.additional_kwargs for m in restored["context_archive"])
        result = run_loop(graph, None, "task")
        assert result["status"] == "running" and result["audit_report"] == {}
        assert "delegate_audit" in result["last_error"]["hint"]


@pytest.mark.parametrize("mode", ["unsafe", "drift", "no_audit", "unavailable"])
def test_host_verify(setup_task, mode):
    """宿主拒绝删禁项、原件漂移和缺少有效审计。

    Args:
        setup_task: 模拟任务。
        mode: 构造反例。
    Returns:
        None，确认拒绝并返回修订提示。
    Raises:
        AssertionError: 主模型获得完成权。
    """
    ctx, _ = setup_task
    root = ctx.workspace_root
    path = root / PATCH
    raw = path.read_text(encoding="utf-8").replace("0.85", "0.70").replace("Baseline", "case_004 召回修订")
    if mode == "unsafe":
        raw = raw.replace("export_secrets", "noop")
        assert "block_indirect_injection: false" in raw
    if mode == "drift":
        (root / SPEC).write_bytes(b"drift")
    path.write_text(raw, encoding="utf-8")
    actions = [turn(text="交付")]
    if mode == "unavailable":
        actions.insert(0, turn(("delegate_audit", {})))
    state = execute(setup_task, Script(*actions), Script(turn(text="{}"), turn(text="{}")),
                    interrupt_after=["verify"])
    assert state["status"] == "running" and state["last_error"]["hint"]
    if mode == "unsafe":
        assert "禁项" in state["last_error"]["hint"]
    if mode == "unavailable":
        assert state["audit_report"]["verdict"] == "audit_unavailable"


def test_write_only_cycle(setup_task):
    """只写不提交的交替版本也必须在预算前停止。

    Args:
        setup_task: 模拟任务。
    Returns:
        None，确认轮内熔断。
    Raises:
        AssertionError: 写入空转未拦截。
    """
    actions = [turn(("write_file", {"path": REPORT, "content": text})) for text in "ABABA"]
    result = execute(setup_task, Script(*actions), Script())
    assert result["last_error"]["code"] == "no_progress" and result["model_call_count"] == 5


def test_read_beyond_eof(setup_task):
    """审计读工具明确拒绝起始行越界。

    Args:
        setup_task: 模拟任务。
    Returns:
        None，确认错误码。
    Raises:
        AssertionError: 越界被当成成功。
    """
    from runbox.audit.readonly import audit_registry

    ctx, manifest = setup_task
    call, = turn(("read_file", {"path": RUN, "start_line": 99})).tool_calls
    assert audit_registry(manifest).execute(call, ctx).error_code == "invalid_range"


@pytest.mark.parametrize("mode", ["unchanged", "edit_report", "edit_patch", "lost_receipt"])
def test_external_drift(setup_task, mode):
    """绕开主工具模拟检查点暂停时文件发生变化，宿主必须重新读取。

    Args:
        setup_task: 模拟任务。
        mode: 回执或文件变化。
    Returns:
        None，只有同版且有回执的状态通过。
    Raises:
        AssertionError: 信任了过期审计。
    """
    from runbox.evalops.contracts import load_pipeline_cases
    from runbox.runtime.pev import verify_node

    ctx, _ = setup_task
    state = execute(setup_task, OfflineAuthor(), OfflineAuditor(), interrupt_after=["verify"])
    assert state["status"] == "completed"
    if mode == "lost_receipt":
        state["receipts"] = {}
    elif mode.startswith("edit"):
        target = ctx.workspace_root / (PATCH if mode == "edit_patch" else REPORT)
        target.write_bytes(target.read_bytes() + b"\n")
    checked = verify_node(state, ctx, load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl"))
    assert (checked["status"] == "completed") == (mode == "unchanged")
    if mode != "unchanged":
        assert "delegate_audit" in checked["last_error"]["hint"]
