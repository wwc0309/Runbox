"""以任务和稳定动作标识绑定容器，重启只处理本任务的可验证运行。"""

import json
import re
import subprocess
import time
from uuid import uuid4

from runbox.storage.database import cancelled, transaction


def allocate(context, action, mode):
    """启动前落库并排除并发重复执行。

    Args:
        context: 任务边界。
        action: 稳定工具调用标识。
        mode: 执行方式。
    Returns:
        运行号和首次认领标记。
    Raises:
        PermissionError: 任务已取消。
    """
    task = context.task_id
    with transaction(context.workspace_root, write=True) as db:
        if cancelled(db, task):
            raise PermissionError("任务已取消")
        run = uuid4().hex
        created = db.execute("""INSERT INTO sandbox_runs VALUES(?,?,?,?,NULL,'RUNNING',?)
            ON CONFLICT(task_id,action_id) DO NOTHING""", (task, action, run, "runbox-" + run, mode))
        row = db.execute("SELECT run_id FROM sandbox_runs WHERE task_id=? AND action_id=?",
                         (task, action)).fetchone()
        return row[0], bool(created.rowcount)


def update(context, run, status, container=None):
    """按归属补记容器或末态。

    Args:
        context: 任务边界。
        run: 预分配运行号。
        status: 执行状态。
        container: 实际容器标识。
    Returns:
        无返回值。
    Raises:
        RuntimeError: 宿主映射失效。
    """
    with transaction(context.workspace_root, write=True) as db:
        changed = db.execute("""UPDATE sandbox_runs SET container_id=coalesce(?,container_id),status=?
            WHERE task_id=? AND run_id=? AND status='RUNNING'""", (container, status, context.task_id, run))
        if not changed.rowcount:
            raise RuntimeError("运行映射失效")


def stopped(context):
    """轮询跨进程取消标志。

    Args:
        context: 任务边界。
    Returns:
        任务是否被取消。
    Raises:
        OSError: 工作区不可读。
    """
    with transaction(context.workspace_root) as db:
        return cancelled(db, context.task_id)


def inspect_owned(run, known):
    """校验名称、双标签和已知长标识。

    Args:
        run: 宿主运行号。
        known: 已知容器标识或空。
    Returns:
        长标识，确认不存在时返回空。
    Raises:
        RuntimeError: 引擎不可用或身份冲突。
    """
    name = "runbox-" + run
    probe = subprocess.run(["docker", "container", "inspect", name], capture_output=True, timeout=8)
    if probe.returncode:
        if b"no such" in probe.stderr.lower():
            return None
        raise RuntimeError("引擎不可达，请稍后对账")
    item = json.loads(probe.stdout)[0]
    labels = item["Config"]["Labels"]
    if (item["Name"] != "/" + name or labels.get("runbox.managed") != "true"
            or labels.get("runbox.run_id") != run or (known and item["Id"] != known)):
        raise RuntimeError("容器身份冲突")
    return item["Id"]


def recover(context):
    """宿主重启后扫尾并复用已经持久化的终态回执。

    Args:
        context: 已确认原宿主退出的任务。
    Returns:
        逐运行对账结论。
    Raises:
        OSError: 持久化回执失败。
    """
    with transaction(context.workspace_root) as db:
        rows = db.execute("SELECT * FROM sandbox_runs WHERE task_id=?", (context.task_id,)).fetchall()
    results = []
    for row in rows:
        run, status = row["run_id"], row["status"]
        if status == "RUNNING":
            try:
                if not re.fullmatch("[a-f0-9]{32}", run) or row["container_name"] != "runbox-" + run:
                    raise RuntimeError("运行映射不符")
                folder = context.workspace_root / ".runbox/executions" / run
                path = folder / "record.json"
                receipt = json.loads(path.read_text(encoding="utf-8")) if path.exists() else dict(
                    task_id=context.task_id, run_id=run)
                if receipt["task_id"] != context.task_id or receipt["run_id"] != run:
                    raise RuntimeError("回执不符")
                cid = row["container_id"]
                if row["mode"] == "docker":
                    # 消失不是成功证据。二次检查覆盖宿主退出时尚在创建的容器。
                    for _ in range(2):
                        found = inspect_owned(run, cid)
                        if found:
                            cid = found
                            subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=12)
                        time.sleep(0.25)
                    if inspect_owned(run, cid):
                        raise RuntimeError("清理未完成")
                status = receipt.get("status")
                if status not in ("COMPLETED", "FAILED", "INTERRUPTED"):
                    if row["mode"] != "docker":
                        raise RuntimeError("无法仅凭旧进程号证明身份")
                    status = "INTERRUPTED"
                    receipt.update(status=status, error_code="interrupted", container_id=cid)
                    folder.mkdir(parents=True, exist_ok=True)
                    temp = folder / "recovered.tmp"
                    temp.write_text(json.dumps(receipt), encoding="utf-8")
                    temp.replace(path)
                update(context, run, status, cid)
            except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError):
                status = "unknown"
        results.append(dict(run_id=run, status=status))
    return results
