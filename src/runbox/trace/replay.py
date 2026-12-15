"""只读 SQLite 录制文件，单步回放不创建检查点或调用执行器。"""

import sqlite3
from contextlib import closing

from runbox.storage.events import Fault, events, row, usage
from runbox.trace.collector import spans
from runbox.workspace.files import digest, safe_path


def verify(folder, item):
    """对比录制时的内容版本，丢失文件单独标注。

    Args:
        folder: 当前工作区。
        item: 当前记录。
    Returns:
        摘要核验结果。
    Raises:
        无主动异常。
    """
    try:
        file = safe_path(folder, item["path"])
        if file.stat().st_nlink != 1 or file.stat().st_size > 8 * 1024 * 1024:
            return "mismatch"
        return "ok" if digest(file.read_bytes()) == item["sha256"] else "mismatch"
    except OSError:
        return "missing"


def replay(workspace, run_id, step=None):
    """按事件前缀还原当时可见的区间、阶段、成本与产物。

    Args:
        workspace: 宿主目录。
        run_id: 运行编号。
        step: 步骤序号。
    Returns:
        离线回放快照。
    Raises:
        Fault: 运行或步号无效。
    """
    path = workspace.resolve() / ".runbox/host_runtime.db"
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        run = row(db, run_id)
        log = events(db, run_id)
        intervals = spans(db, run_id)
    if step is not None and not 0 <= step <= len(log):
        raise Fault(400, "回放步号越界")
    folder = workspace.resolve() / "workspaces" / (run["session_id"] or run_id)
    timeline, visible, phases, artifacts = log[:step], {}, [], []
    counts = usage()
    for seq, event in enumerate(timeline, 1):
        if event["seq"] != seq:
            raise Fault(409, "事件序列不连续")
        payload = event["payload"]
        if event["type"].startswith("span."):
            visible[payload["id"]] = payload
        if event["type"] in ("run.created", "run.phase"):
            phases.append(dict(phase=payload.get("phase", "plan"), first_seq=seq))
        if phases:
            phases[-1]["last_seq"] = seq
        if event["type"] == "artifact.created":
            artifacts.append(dict(path=payload["path"], sha256=payload["sha256"], status=verify(folder, payload)))
        if event["type"] == "usage.updated":
            counts = payload
    return dict(run_id=run_id, events=timeline, phases=phases, artifacts=artifacts,
                spans=[visible[x["id"]] for x in intervals if x["id"] in visible],
                recorded_usage=counts, replay_tokens=0)
