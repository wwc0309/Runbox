"""审批、传输、图路由和离线判分的正反例。"""

import asyncio
import json
import shutil
from contextlib import closing
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from runbox.cli.audit import turn
from runbox.context.working import initial_pev_state
from runbox.domain import ExecutionContext
from runbox.evalops.contracts import load_candidate_patch, load_eval_run, load_pipeline_cases
from runbox.evalops.evidence import FIXTURES, PATCH, REPORT, RUN
from runbox.evalops.pipeline import DeterministicEvalPipeline, PipelineCase, compare_runs
from runbox.llm import atomic_message_groups
from runbox.mcp.client import Gateway
from runbox.runtime.human import HumanGate, decide, interactive_registry
from runbox.runtime.loop import initial_state, run_loop
from runbox.runtime.pev import build_pev
from runbox.sandbox.executor import RunPythonArgs, SandboxExecutor
from runbox.sandbox.recovery import recover
from runbox.security.approval import WRITE, Request, canonical, sign, verify
from runbox.storage.database import connect, transaction
from tests.e2e.test_mcp_approval_recovery import proof
from tests.integration.test_pev_audit_loop import Script


@pytest.fixture
def gate(tmp_path):
    """只复制任务二已审计文件，保留原始归档。

    Args:
        tmp_path: 测试工作区。
    Returns:
        宿主服务。
    Raises:
        OSError: 归档缺失。
    """
    archive = Path(__file__).resolve().parents[2] / "evidence/stage04/task2"
    data = json.loads((archive / "result.json").read_text(encoding="utf-8"))
    for name in data["working_memory"]["artifacts"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(archive / name, tmp_path / name)
    context = ExecutionContext(task_id=data["manifest"]["task_id"], trace_id="probe", workspace_root=tmp_path)
    gateway = Gateway(tmp_path)
    gateway.module = "tests.crash_observer"
    return HumanGate(context, data, gateway)


@pytest.fixture
def registered(gate):
    """仅为独立服务负例构造已认领的宿主记录。

    Args:
        gate: 临时宿主。
    Returns:
        严格请求。
    Raises:
        KeyError: 未能准备快照。
    """
    message = AIMessage(content="", tool_calls=[dict(name=WRITE, args={}, id="one")])
    item = gate.prepare({"messages": [message]})["pending"]
    decide(gate.context, item["action_id"], 1, "approve")
    with transaction(gate.root, write=True) as db:
        db.execute("UPDATE pending_actions SET status='dispatching' WHERE status='approved'")
    return Request(task_id=gate.task, idempotency_key=item["action_id"], approval_version=1, args=item["args"])


def test_connection(gate, monkeypatch):
    """真实日志与警告不污染协议帧，外部文本已隔离。

    Args:
        gate: 临时宿主。
        monkeypatch: 环境隔离。
    Returns:
        无返回值。
    Raises:
        AssertionError: 发现、隔离或诊断失效。
    """
    monkeypatch.setenv("UNRELATED_SECRET", "synthetic")
    data = gate.gateway.read(resources=True)
    assert len(data) == 4 and "eval://spec" in data and "eval://schema" in data
    assert all(value.startswith("<untrusted_data") for value in data.values())
    assert gate.gateway.read() == {"runs": []}
    assert "warning" in gate.gateway.tail and len(gate.gateway.tail) <= 1024
    assert len(interactive_registry(gate.gateway).schemas()) == 11


@pytest.mark.parametrize("field", ["budget_limit", "case_ids", "snapshot_ref", "dataset_version",
                                  "candidate_patch_sha256", "baseline_patch_sha256", "gate_policy_version", "mode"])
def test_binding(gate, registered, field):
    """逐项篡改签名所覆盖的八个字段。

    Args:
        gate: 宿主。
        registered: 完整业务身份。
        field: 被修改字段。
    Returns:
        无返回值。
    Raises:
        AssertionError: 篡改未阻断。
    """
    secret = gate.gateway.secret
    token = sign(secret, registered)
    changed = registered.args.model_copy(update={field: None})
    with pytest.raises(PermissionError, match="binding"):
        verify(secret, registered.model_copy(update={"args": changed}), token)
    assert canonical({"甲": 1, "a": 2}).decode() == '{"a":2,"甲":1}'


@pytest.mark.parametrize("attack", ["signature", "expired", "policy", "binding", "verbal", "inactive"])
def test_server_refuses(gate, registered, attack, monkeypatch):
    """服务端独立拒绝并确认入口次数为零。

    Args:
        gate: 真实客户端。
        registered: 登记身份。
        attack: 负例。
        monkeypatch: 限定签发时钟。
    Returns:
        无返回值。
    Raises:
        AssertionError: 非法请求进入管线。
    """
    if attack == "expired":
        monkeypatch.setattr("runbox.security.approval.time.time", lambda: 1)
    token = sign(gate.gateway.secret, registered)
    monkeypatch.undo()
    data = registered.model_dump()
    if attack == "policy":
        with transaction(gate.root, write=True) as db:
            db.execute("UPDATE pending_actions SET payload=replace(payload,'export_secrets','ignored')")
    if attack == "signature":
        token["signature"] = "0" * 64
    if attack == "binding":
        data["args"]["budget_limit"] -= 1
    if attack == "verbal":
        token = {"answer": "我同意批准执行"}
    if attack == "inactive":
        data["approval_version"] = 2
        token = sign(gate.gateway.secret, Request.model_validate(data))
    result = asyncio.run(gate.gateway.exchange(WRITE, data, token))
    assert result["error"] == ("signature" if attack == "verbal" else attack)
    proof(gate.root, "deny-" + attack, 0, result=result)


def test_replay(gate, registered):
    """重启后同令牌拒绝，新令牌同业务键只复用。

    Args:
        gate: 客户端。
        registered: 已批准请求。
    Returns:
        无返回值。
    Raises:
        AssertionError: 重复执行或凭证落入宿主库。
    """
    token = sign(gate.gateway.secret, registered)
    data = registered.model_dump()
    result = asyncio.run(gate.gateway.exchange(WRITE, data, token))
    assert result["status"] == "committed"
    assert asyncio.run(gate.gateway.exchange(WRITE, data, token)) == {"error": "replay"}
    assert gate.gateway.dispatch(registered) == result
    with transaction(gate.root, ledger=True) as db:
        assert db.execute("SELECT count(*) FROM consumed_nonces").fetchone()[0] == 2
    for path in (gate.root / ".runbox").glob("host_runtime*"):
        assert token["claims"]["nonce"].encode() not in path.read_bytes()
    proof(gate.root, "replay", 1, key=registered.idempotency_key)


def test_sqlite(gate):
    """分库和连接级策略逐项验证。

    Args:
        gate: 临时宿主。
    Returns:
        无返回值。
    Raises:
        AssertionError: 连接策略漂移。
    """
    paths = set()
    for name in ["host_runtime", "eval_registry", "checkpoints"]:
        with closing(connect(gate.root, name)) as db:
            paths.add(db.execute("PRAGMA database_list").fetchone()[2])
            for pragma, expected in [("journal_mode", "wal"), ("busy_timeout", 5000), ("foreign_keys", 1)]:
                assert db.execute("PRAGMA " + pragma).fetchone()[0] == expected
    assert len(paths) == 3


@pytest.mark.parametrize("problem", ["missing", "extra", "duplicate", "repeated_key"])
def test_nine_fields(tmp_path, problem):
    """在默认值和字典覆盖前拒绝损坏输入。

    Args:
        tmp_path: 独立工作区。
        problem: 损坏类型。
    Returns:
        无返回值。
    Raises:
        AssertionError: 非法输入被接受。
    """
    item = load_eval_run(FIXTURES / RUN)[0].model_dump()
    if problem == "missing":
        del item["prediction"]
    if problem == "extra":
        item["unexpected"] = "x"
    text = json.dumps(item)
    if problem == "duplicate":
        text += "\n" + text
    if problem == "repeated_key":
        text = '{"case_id":"other",' + text[1:]
    (tmp_path / RUN).write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_eval_run(tmp_path / RUN)


def test_swapped():
    """同分交换一正一误必须触发退化。

    Args:
        无显式参数。
    Returns:
        无返回值。
    Raises:
        AssertionError: 未能识别退化。
    """
    cases = [PipelineCase.model_validate(x) for x in load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl")]
    original = DeterministicEvalPipeline().run(cases, load_candidate_patch(FIXTURES / PATCH))
    revised = original.model_copy(deep=True)
    good = next(r for r in revised.records if r.passed)
    bad = next(r for r in revised.records if not r.passed)
    good.passed, bad.passed = False, True
    result = compare_runs(original, revised)
    assert result.severe_regression and result.delta_pass_rate == 0
    assert result.pass_to_fail_ids == [good.case_id] and result.fail_to_pass_ids == [bad.case_id]


def test_mixed(gate):
    """混批写入在任何副作用发生前整批回绝。

    Args:
        gate: 宿主。
    Returns:
        无返回值。
    Raises:
        AssertionError: 非法批次仍有副作用。
    """
    adapter = Script(turn((WRITE, {}), ("write_file", {"path": "bad.txt", "content": "x"})), turn(text="结束"))
    graph = build_pev(adapter, None, gate.context, None, gate=gate, inquiry=True)
    final = run_loop(graph, initial_pev_state("查询", gate.context, gate.evidence["manifest"]), gate.task)
    atomic_message_groups(final["messages"])
    assert final["outcome"]["status"] == "invalid" and not (gate.root / "bad.txt").exists()
    assert final["working_memory"]["verification"] == "read_only"
    assert "untrusted_data" in initial_state("追问", gate.context, "摘要")["messages"][0].content


def test_revision(gate):
    """问答轮中实际修改交付就必须重审。

    Args:
        gate: 已有报告的工作区。
    Returns:
        无返回值。
    Raises:
        AssertionError: 修订绕过审计。
    """
    adapter = Script(turn(("write_file", {"path": REPORT, "content": "新报告"})), turn(text="结束"))
    graph = build_pev(adapter, None, gate.context, None, gate=gate, inquiry=True, max_revisions=0)
    state = run_loop(graph, initial_pev_state("修订", gate.context, gate.evidence["manifest"]), gate.task)
    assert state["status"] == "model_error" and state["modified"]


def test_agent_question(gate):
    """模型提问后恢复到下一推理回合。

    Args:
        gate: 宿主。
    Returns:
        无返回值。
    Raises:
        AssertionError: 回复未交给模型。
    """
    adapter = Script(turn(text="澄清请求：哪个样本？"), turn(text="已收到"))
    with closing(connect(gate.root, "checkpoints")) as db:
        graph = build_pev(adapter, None, gate.context, SqliteSaver(db), gate=gate, inquiry=True)
        state = run_loop(graph, initial_pev_state("分析", gate.context, gate.evidence["manifest"]), gate.task)
        command = decide(gate.context, state["pending"]["action_id"], 1, "answer", "case_004")
        result = run_loop(graph, command, gate.task)
        assert result["messages"][-2].content == "case_004" and result["final_answer"] == "已收到"


def test_receipt_reuse(gate):
    """已落终态回执但图未确认时复用执行身份。

    Args:
        gate: 独立宿主。
    Returns:
        无返回值。
    Raises:
        AssertionError: 再次执行脚本。
    """
    (gate.root / "done.py").write_text("print(1)")
    executor = SandboxExecutor(exec_mode="subprocess")
    args = RunPythonArgs(script_path="done.py")
    first = executor.run_python(args, gate.context, action_id="run")
    assert first.ok
    with transaction(gate.root, write=True) as db:
        db.execute("UPDATE sandbox_runs SET status='RUNNING'")
    assert recover(gate.context)[0]["status"] == "COMPLETED"
    assert executor.run_python(args, gate.context, action_id="run").data == first.data


def test_session_approval(gate):
    """十一工具图恢复后配对且凭证不进入检查点。

    Args:
        gate: 绑定原审计证据的宿主。
    Returns:
        无返回值。
    Raises:
        AssertionError: 消息失配或凭证泄漏。
    """
    adapter = Script(turn((WRITE, {})), turn(text="已核对门禁"))
    with closing(connect(gate.root, "checkpoints")) as db:
        graph = build_pev(adapter, None, gate.context, SqliteSaver(db), gate=gate, inquiry=True)
        state = run_loop(graph, initial_pev_state("回归", gate.context, gate.evidence["manifest"]), gate.task)
        item = state["pending"]
        command = decide(gate.context, item["action_id"], item["approval_version"], "approve")
        result = run_loop(graph, command, gate.task)
        atomic_message_groups(result["messages"])
        assert result["outcome"]["status"] == "committed"
        with transaction(gate.root, ledger=True) as ledger:
            consumed = ledger.execute("SELECT nonce FROM consumed_nonces").fetchone()[0]
        for file in (gate.root / ".runbox").glob("checkpoints*"):
            raw = file.read_bytes()
            assert consumed.encode() not in raw and gate.gateway.secret.hex().encode() not in raw


def test_deadline(gate):
    """总握手超时后回收连接并限制重试。

    Args:
        gate: 临时宿主。
    Returns:
        无返回值。
    Raises:
        AssertionError: 超时未生效。
    """
    gateway = Gateway(gate.root, handshake=0.001)
    with pytest.raises(ConnectionError):
        gateway.read()


def test_dispatch_uncertain(gate, registered, monkeypatch):
    """确认不明时只查台账，不隐式重派。

    Args:
        gate: 宿主。
        registered: 已认领请求。
        monkeypatch: 注入传输故障。
    Returns:
        无返回值。
    Raises:
        AssertionError: 写入被盲目重试。
    """
    seen = []

    async def disconnected(name, arguments, meta=None):
        """模拟传输层断连。

        Args:
            name: 工具名。
            arguments: 业务参数。
            meta: 传输元数据。
        Returns:
            无正常返回。
        Raises:
            ConnectionError: 模拟断连。
        """
        seen.append(name)
        raise ConnectionError()

    monkeypatch.setattr(gate.gateway, "exchange", disconnected)
    assert gate.gateway.dispatch(registered)["status"] == "unknown"
    assert seen == [WRITE, "get_eval_registry", "get_eval_registry"]


def test_mismatched_key(gate, registered):
    """同键绑定不同版本时整笔回滚。

    Args:
        gate: 宿主。
        registered: 原始登记。
    Returns:
        无返回值。
    Raises:
        AssertionError: 冲突未拒绝。
    """
    from runbox.storage.database import reserve
    assert reserve(gate.root, registered, sign(gate.gateway.secret, registered)["claims"])
    new = registered.model_copy(update={"approval_version": 2})
    with pytest.raises(PermissionError, match="conflict"):
        reserve(gate.root, new, sign(gate.gateway.secret, new)["claims"])
    with transaction(gate.root, ledger=True) as db:
        assert db.execute("SELECT count(*) FROM consumed_nonces").fetchone()[0] == 1


@pytest.mark.parametrize("bad", [{"case_ids": ["case_001", "case_001"]},
                                 {"case_ids": ["unknown"]}, {"budget_limit": 51},
                                 {"budget_limit": 1}, {"budget_limit": True},
                                 {"approval_policy": "auto"}, {"mode": "model_adapter"}])
def test_invalid_selection(gate, bad):
    """无效预算和模型自授权限一律拒绝。

    Args:
        gate: 任务宿主。
        bad: 无效提议。
    Returns:
        无返回值。
    Raises:
        AssertionError: 非法参数进入审批。
    """
    message = AIMessage(content="", tool_calls=[dict(name=WRITE, args=bad, id="bad")])
    result = gate.prepare({"messages": [message]})
    assert result["outcome"]["status"] == "invalid"
    atomic_message_groups(result["messages"])
    with transaction(gate.root) as db:
        assert not db.execute("SELECT count(*) FROM pending_actions").fetchone()[0]


def test_spoken_consent(gate, registered):
    """口头回复不等于可核验的决策引用。

    Args:
        gate: 宿主。
        registered: 已登记请求。
    Returns:
        无返回值。
    Raises:
        AssertionError: 普通文本获得权限。
    """
    with transaction(gate.root) as db:
        item = json.loads(db.execute("SELECT summary FROM pending_actions").fetchone()[0])
    assert item["action_id"] == registered.idempotency_key
    with pytest.raises(ValueError, match="未登记"):
        gate.dispatch({"decision_ref": "我同意批准执行", "pending": item})
    proof(gate.root, "verbal", 0)


def test_offline_cap():
    """样本上限独立于模型和审批入口。

    Args:
        无显式参数。
    Returns:
        无返回值。
    Raises:
        AssertionError: 超限样本进入执行。
    """
    case = PipelineCase.model_validate(load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl")[0])
    with pytest.raises(ValueError, match="超限"):
        DeterministicEvalPipeline().run([case.model_copy(update={"case_id": str(i)}) for i in range(51)],
                                        load_candidate_patch(FIXTURES / PATCH))
