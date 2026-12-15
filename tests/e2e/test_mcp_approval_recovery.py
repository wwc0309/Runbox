"""四类故障使用独立宿主、真实协议子进程和原工作区取证。"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from runbox.storage.database import transaction

PROJECT = Path(__file__).resolve().parents[2]


def spawn(root, op, *extra, task="job", hold=False):
    """启动独立解释器并限定源码目录。

    Args:
        root: 临时工作区。
        op: 命令。
        extra: 附加参数。
        task: 宿主线程。
        hold: 是否停留待杀。
    Returns:
        真实进程句柄。
    Raises:
        OSError: 启动失败。
    """
    args = [str(root), task, *extra] if op == "sandbox" else ["--workspace", str(root), "--task", task, *extra]
    env = dict(os.environ, PYTHONPATH=str(PROJECT / "src"), PYTHONUTF8="1", RB_HOLD="1" if hold else "")
    return subprocess.Popen([sys.executable, "-B", "-m", "tests.crash_observer", op, *args],
                            cwd=PROJECT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def run(root, op, *extra, task="job"):
    """收集新进程的真实结果。

    Args:
        root: 工作区。
        op: 操作。
        extra: 参数。
        task: 任务标识。
    Returns:
        命令回执。
    Raises:
        AssertionError: 运行失败。
    """
    child = spawn(root, op, *extra, task=task)
    out, err = child.communicate(timeout=55)
    assert child.returncode == 0, err
    return json.loads(out)


def events(root):
    """从独立日志读取实际启动事实。

    Args:
        root: 工作区。
    Returns:
        观测记录列表。
    Raises:
        OSError: 日志不可读。
    """
    path = root / "observer.log"
    return path.read_text().splitlines() if path.exists() else []


def proof(root, name, count, **data):
    """核对独立启动次数并归档脱敏事实。

    Args:
        root: 工作区。
        name: 窗口名。
        count: 正确启动次数。
        data: 附加证据。
    Returns:
        无返回值。
    Raises:
        AssertionError: 启动数异常。
    """
    log = events(root)
    assert sum(line.startswith("entry ") for line in log) == count
    folder = root / "proof"
    folder.mkdir(exist_ok=True)
    (folder / (name + ".json")).write_text(json.dumps(
        dict(starts=count, observer=log, **data), ensure_ascii=False, indent=2), encoding="utf-8")


def decision(summary):
    """仅提交宿主展示的身份和版本。

    Args:
        summary: 挂起摘要。
    Returns:
        命令参数。
    Raises:
        KeyError: 缺失身份。
    """
    return ["--action", summary["action_id"], "--version", str(summary["approval_version"])]


def test_pending_restart_and_regression(tmp_path):
    """强停待审宿主并竞争批准，核对真实门禁与取消后保留。

    Args:
        tmp_path: 独立工作区。
    Returns:
        无返回值。
    Raises:
        AssertionError: 出现重复派发或指标丢失。
    """
    child = spawn(tmp_path, "start", "--import-baseline", hold=True)
    try:
        pending = json.loads(child.stdout.readline())
        assert child.poll() is None
    finally:
        child.kill()
        child.wait(timeout=10)
    assert run(tmp_path, "resume") == pending
    assert pending["fields"]["thresholds.min_retrieval_score"] == [0.85, 0.7]
    proof(tmp_path, "01-pending", 0, pending=pending, killed_pid=child.pid)
    workers = [spawn(tmp_path, "approve", *decision(pending)) for _ in range(2)]
    outputs = [p.communicate(timeout=55) for p in workers]
    assert sorted(p.returncode for p in workers) == [0, 2], outputs
    result = json.loads(next(out for out, err in outputs if out))
    assert result["status"] == "committed"
    assert result["metrics"]["candidate_pass_rate"] == 0.625
    assert result["metrics"]["baseline_pass_rate"] == 0.5
    assert not result["metrics"]["gate_passed"]
    assert result["case_diffs"]["fail_to_pass_ids"] == ["case_004"]
    run(tmp_path, "cancel")
    run(tmp_path, "cancel")
    assert run(tmp_path, "registry", "--action", pending["action_id"])["runs"] == [result]
    proof(tmp_path, "task3", 1, result=result, decisions=[p.returncode for p in workers])


@pytest.mark.parametrize("phase", ["reserved", "entry", "committed"])
def test_lost_reply(tmp_path, phase):
    """强退服务后按原键取证，禁止重复启动。

    Args:
        tmp_path: 临时目录。
        phase: 断连点。
    Returns:
        无返回值。
    Raises:
        AssertionError: 对账不符。
    """
    pending = run(tmp_path, "start", "--import-baseline")
    (tmp_path / ("kill-" + phase)).touch()
    result = run(tmp_path, "approve", *decision(pending))
    assert result["status"] == ("committed" if phase == "committed" else "reserved")
    assert bool(result["metrics"]) == (phase == "committed")
    assert result["idempotency_key"] == pending["action_id"]
    assert len({e for e in events(tmp_path) if e.startswith("server ")}) >= 2
    assert run(tmp_path, "resume") == result
    proof(tmp_path, "02-" + phase, int(phase != "reserved"), result=result)


@pytest.mark.parametrize("operation", ["reject", "whitespace", "cancel", "expired"])
def test_refusal(tmp_path, operation):
    """拒绝、漂移、取消和过期都不能发出真实写请求。

    Args:
        tmp_path: 临时目录。
        operation: 失效原因。
    Returns:
        无返回值。
    Raises:
        AssertionError: 原版本未冻结。
    """
    item = run(tmp_path, "start", "--import-baseline")
    if operation == "whitespace":
        with (tmp_path / "candidate_patch.yaml").open("ab") as out:
            out.write(b" ")
    if operation == "expired":
        with transaction(tmp_path, write=True) as db:
            db.execute("UPDATE pending_actions SET expires_at=0")
    verb = operation if operation in ("cancel", "reject") else "approve"
    result = run(tmp_path, verb, *decision(item))
    expected = dict(reject="rejected", whitespace="superseded", cancel="cancelled", expired="expired")
    assert result["status"] == expected[operation]
    if operation == "cancel":
        run(tmp_path, "cancel")
    assert run(tmp_path, "resume") == result
    stale = spawn(tmp_path, "approve", *decision(item))
    stale.communicate(timeout=20)
    assert stale.returncode == 2
    proof(tmp_path, "04-" + operation, 0, result=result, action=item["action_id"])


def test_clarification(tmp_path):
    """不同进程回答澄清，口头同意没有审批效力。

    Args:
        tmp_path: 原线程工作区。
    Returns:
        无返回值。
    Raises:
        AssertionError: 澄清越权。
    """
    item = run(tmp_path, "ask", "--text", "需要哪份报告？")
    invalid = spawn(tmp_path, "approve", *decision(item))
    invalid.communicate(timeout=20)
    assert invalid.returncode == 2
    result = run(tmp_path, "answer", *decision(item), "--text", "我同意批准执行")
    assert result == {"status": "answered", "reply": "我同意批准执行"}
    proof(tmp_path, "clarification", 0, result=result)


def running(root, task, mode):
    """仅在原库和真实容器同时就绪后返回。

    Args:
        root: 工作区。
        task: 所属任务。
        mode: 执行模式。
    Returns:
        真实进程与回执。
    Raises:
        AssertionError: 未在限时内就绪。
    """
    proc = spawn(root, "sandbox", mode, task=task)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(proc.communicate())
        with transaction(root) as db:
            row = db.execute("SELECT * FROM sandbox_runs WHERE task_id=?", (task,)).fetchone()
        if row and (row["container_id"] or mode == "subprocess"):
            path = root / ".runbox/executions" / row["run_id"] / "record.json"
            if path.exists():
                try:
                    receipt = json.loads(path.read_text(encoding="utf-8"))
                except (PermissionError, json.JSONDecodeError):
                    time.sleep(0.02)
                    continue
                if mode == "subprocess" and receipt.get("pid"):
                    return proc, receipt
                if mode == "docker" and receipt.get("container_id") and alive(receipt):
                    return proc, receipt
        time.sleep(0.08)
    proc.kill()
    raise AssertionError("未看到执行开始")


def alive(receipt):
    """独立核对实际长标识、运行态和标签。

    Args:
        receipt: 沙箱回执。
    Returns:
        容器是否确实在运行。
    Raises:
        AssertionError: 归属错误。
    """
    probe = subprocess.run(["docker", "inspect", receipt["container_id"]], capture_output=True)
    if probe.returncode:
        return False
    item = json.loads(probe.stdout)[0]
    assert item["Name"] == "/" + receipt["container_name"]
    assert item["Config"]["Labels"]["runbox.run_id"] == receipt["run_id"]
    assert item["Config"]["Labels"]["runbox.managed"] == "true"
    return item["State"]["Running"]


def test_docker_host_exit(tmp_path):
    """强杀宿主并对账，邻任务在清理后继续运行。

    Args:
        tmp_path: 双任务工作区。
    Returns:
        无返回值。
    Raises:
        AssertionError: 清错容器或重复执行。
    """
    (tmp_path / "sleep.py").write_text("import time\ntime.sleep(50)")
    peer, other = running(tmp_path, "neighbor", "docker")
    try:
        host, receipt = running(tmp_path, "job", "docker")
        host.kill()
        host.wait(timeout=10)
        assert alive(receipt)
        data = run(tmp_path, "reconcile")
        assert data["runs"] == [{"run_id": receipt["run_id"], "status": "INTERRUPTED"}]
        assert not alive(receipt) and alive(other)
        assert run(tmp_path, "reconcile") == data
        proof(tmp_path, "03-docker", 0, host=host.pid, runs=data["runs"],
              container=receipt["container_id"], neighbor_alive=other["container_id"])
    finally:
        run(tmp_path, "cancel", task="neighbor")
        peer.communicate(timeout=20)
        assert not alive(other)


@pytest.mark.parametrize("mode", ["docker", "subprocess"])
def test_real_cancel(tmp_path, mode):
    """通过真实取消入口终止运行并重新打开原库。

    Args:
        tmp_path: 临时目录。
        mode: 容器或降级进程。
    Returns:
        无返回值。
    Raises:
        AssertionError: 仍在运行或未记录取消。
    """
    (tmp_path / "sleep.py").write_text("import time\ntime.sleep(50)")
    host, receipt = running(tmp_path, "job", mode)
    run(tmp_path, "cancel")
    out, err = host.communicate(timeout=30)
    assert host.returncode == 0, err
    result = json.loads(out)
    assert result["error_code"] == "cancelled"
    if mode == "docker":
        assert not alive(receipt)
    assert result["data"]["exit_code"] != 0
    run(tmp_path, "cancel")
    data = run(tmp_path, "reconcile")
    assert data["runs"] == [{"run_id": receipt["run_id"], "status": "FAILED"}]
    proof(tmp_path, "04-" + mode, 0, runs=data["runs"], pid=receipt["pid"],
          container=receipt.get("container_id"), exit_code=result["data"]["exit_code"],
          error=result["error_code"])
