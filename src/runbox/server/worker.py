"""以数据库为任务队列，固定数量的线程各自管理完整同步图生命周期。"""

import json
import threading
import sqlite3
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from runbox.cli.attribution import verify_attribution_outputs
from runbox.cli.audit import OfflineAuditor, OfflineAuthor, turn
from runbox.context.boundaries import wrap_untrusted
from runbox.context.working import initial_pev_state
from runbox.domain import ExecutionContext
from runbox.evalops.evidence import PATCH, REPORT, RUN, SPEC
from runbox.runtime.human import HumanGate, decide
from runbox.runtime.loop import run_loop
from runbox.runtime.pev import build_pev
from runbox.sandbox.recovery import recover
from runbox.security.approval import WRITE
from runbox.server.views import approval, files
from runbox.storage.database import cancel, cancelled, connect, transaction
from runbox.storage.events import TERMINAL, clean, emit, now, row
from runbox.storage.turns import get_card, transition
from runbox.trace.collector import Collector, ObservedModel
from runbox.workspace.files import write_bytes

ARCHIVE = Path(__file__).resolve().parents[3] / "evidence/stage04/task2"


class Offline:
    """离线调度已验收的统计脚本、独立审计与真实审批工具。"""

    def __init__(self, run):
        """保留冻结意图，重建后从检查点消息判断进度。

        Args:
            run: 持久运行投影。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.run = run

    async def generate(self, request):
        """从已配对消息推导下一步，用户文本没有授权语义。

        Args:
            request: 请求对象。
        Returns:
            规范模型回合。
        Raises:
            无主动异常。
        """
        messages = request.messages
        history = [m for m in messages if isinstance(m, AIMessage)]
        if "澄清" in self.run["goal"] or self.run["goal"].lower() == "clarify":
            if not history:
                return turn(text="澄清请求：请说明希望进一步核对的样本或指标。")
            return turn(text="已记录澄清：" + messages[-2].content[:300])
        if self.run["task_kind"] == "audit_revision":
            return await OfflineAuthor().generate(request)
        if self.run["task_kind"] == "regression":
            if not history:
                return turn((WRITE, {"budget_limit": 50}))
            return turn(text="审批流程已结束，请查阅审批结果和实验台账。")
        if not history:
            return turn(("load_skill", {"name": "badcase_attribution"}))
        if len(history) == 1:
            return turn(("run_python", dict(script_path="skills/badcase_attribution/analyze.py",
                                            input_paths=[RUN, SPEC])))
        last = next(m for m in reversed(messages) if isinstance(m, ToolMessage))
        return turn(text="统计执行完成，请查看指标、分布图与报告。" if last.status == "success" else "执行失败，请检查沙箱。")


def prepare(folder):
    """仅在首次初始化导入已通过的冻结凭据，后续轮次不覆盖用户产物。

    Args:
        folder: 当前工作区。
    Returns:
        已验证来源的交付记录。
    Raises:
        OSError: 导入失败。
    """
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / ".runbox" / "delivery.json"
    if record.exists():
        return json.loads(record.read_text(encoding="utf-8"))
    data = json.loads((ARCHIVE / "result.json").read_text(encoding="utf-8"))
    for path in (*data["manifest"]["sha256"], PATCH, REPORT):
        if not (folder / path).exists():
            write_bytes(folder, path, (ARCHIVE / path).read_bytes())
    save_delivery(folder, data)
    return data


def save_delivery(folder, data):
    """原子替换下一轮审批使用的同版审计证据。

    Args:
        folder: 当前工作区。
        data: 已校验的输入。
    Returns:
        无。
    Raises:
        OSError: 私有记录写入失败。
    """
    private = folder / ".runbox"
    private.mkdir(exist_ok=True)
    temp = private / "delivery.tmp"
    temp.write_text(json.dumps({k: data[k] for k in ("manifest", "working_memory", "receipts", "status")}),
                    encoding="utf-8")
    temp.replace(private / "delivery.json")


def pause(store, run, context, data, pending):
    """从已提交检查点重建卡片，取消与挂起通过同一宿主事务竞争。

    Args:
        store: 宿主存储。
        run: 持久运行投影。
        context: 当前任务上下文。
        data: 已校验的输入。
        pending: 待处理动作标识。
    Returns:
        无。
    Raises:
        无主动异常。
    """
    rid, key = run["run_id"], pending["action_id"]
    if pending["kind"] == "question":
        card = dict(clarification_id=key, run_id=rid, turn_index=run["turn_index"],
                    question=pending["question"], status="pending", ts=now())
        kind, status = "clarification.requested", "interrupted"
    else:
        with transaction(context.workspace_root) as db:
            raw = json.loads(db.execute("SELECT payload FROM pending_actions WHERE action_id=?", (key,)).fetchone()[0])
        card = approval(pending, raw, data)
        kind, status = "approval.requested", "pending_approval"
    with store.open(True) as db:
        if cancelled(db, rid):
            raise InterruptedError()
        db.execute("INSERT INTO cards VALUES(?,?,?,?)", (key, rid, json.dumps(card), pending["expires_at"]))
        emit(db, rid, kind, card, source=key)
        transition(db, rid, status, pending=key)


def finish(db, rid, status, answer=""):
    """结束前关闭仍在展示的审批或澄清卡。

    Args:
        db: 已开启事务的数据库连接。
        rid: 当前运行号。
        status: 目标状态。
        answer: 公开答复。
    Returns:
        无。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    run = row(db, rid)
    if cancelled(db, rid):
        status, answer = "cancelled", ""
    key = run["pending_id"]
    if key:
        card = get_card(db, key)
        question = "clarification_id" in card
        card.update(status="cancelled" if question else "superseded")
        db.execute("UPDATE cards SET body=? WHERE id=?", (json.dumps(card), key))
        emit(db, rid, "clarification.resolved" if question else "approval.resolved", card)
    transition(db, rid, status, answer=answer)


class Worker:
    """固定消费者数量，队列只存在于 SQLite，避免线程池内部无限堆积任务。"""

    def __init__(self, store, model=Offline, workers=4):
        """设置并发上限、按会话的互斥集合及离线工厂。

        Args:
            store: 宿主存储。
            model: 离线模型。
            workers: 传入的 workers 参数。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.store, self.model, self.workers = store, model, workers
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="runbox")
        self.lock = threading.Lock()
        self.active = set()
        self.wake = threading.Event()
        self.shutdown = threading.Event()
        self.errors = {}

    def start(self):
        """只对账上个实例中断的任务，不盲目重派外部动作。

        Args:
            无。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        with self.store.open() as db:
            stale = db.execute("SELECT * FROM runs WHERE status='running'").fetchall()
        for run in stale:
            rid = run["run_id"]
            folder = self.store.folder(run)
            if folder.exists():
                recover(ExecutionContext(task_id=rid, trace_id=rid, workspace_root=folder))
            with self.store.open(True) as db:
                finish(db, rid, "interrupted")
        for _ in range(self.workers):
            self.pool.submit(self.consume)
        self.wake.set()

    def close(self):
        """停止认领，等待有限数量的在途工作线程退出。

        Args:
            无。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.shutdown.set()
        self.wake.set()
        self.pool.shutdown(wait=True)

    def cancel(self, rid):
        """在途执行由沙箱轮询终止，挂起或排队动作立即冻结。

        Args:
            rid: 当前运行号。
        Returns:
            无。
        Raises:
            Fault: 运行不存在。
        """
        with self.store.open(True) as db:
            run = row(db, rid)
            if run["status"] in TERMINAL and not run["pending_id"]:
                return
            db.execute("INSERT OR IGNORE INTO cancellation_flags VALUES(?)", (rid,))
            if run["status"] != "running":
                finish(db, rid, "cancelled")
        folder = self.store.folder(run)
        if folder.exists():
            cancel(folder, rid)

    def claim(self):
        """内存互斥防止尾部清理重叠，短写事务在数据库中唯一认领。

        Args:
            无。
        Returns:
            运行、锁键与恢复意图，空队列返回空值。
        Raises:
            无主动异常。
        """
        with self.lock, self.store.open(True) as db:
            for run in db.execute("SELECT * FROM runs WHERE status='queued' ORDER BY rowid"):
                key = run["session_id"] or run["run_id"]
                if key not in self.active:
                    transition(db, run["run_id"], "running")
                    self.active.add(key)
                    return run, key

    def consume(self):
        """每次只持有一个任务，图中断后无条件归还槽位。

        Args:
            无。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        while not self.shutdown.is_set():
            self.wake.wait(1)
            self.wake.clear()
            while not self.shutdown.is_set():
                try:
                    job = self.claim()
                except sqlite3.OperationalError:
                    # 临时写锁竞争不能让固定消费者永久退出。
                    break
                if job is None:
                    break
                run, key = job
                rid = run["run_id"]
                try:
                    self.execute(run)
                except Exception as exc:
                    # 只保留类型与行号，异常文本可能包含第三方私有参数。
                    self.errors[rid] = [type(exc).__name__, *[f"{x.name}:{x.lineno}" for x in traceback.extract_tb(exc.__traceback__)]]
                    with self.store.open(True) as db:
                        finish(db, rid, "failed", "执行失败，请检查输入、交付版本及沙箱状态。")
                finally:
                    with self.lock:
                        self.active.remove(key)

    def execute(self, run):
        """线程独占建连、建图、同步调用、保存与关闭过程。

        Args:
            run: 持久运行投影。
        Returns:
            无。
        Raises:
            Exception: 图错误统一由消费者收口。
        """
        rid, folder = run["run_id"], self.store.folder(run)
        trace = Collector(self.store, run)
        data = prepare(folder)
        config = json.loads(run["config_json"])
        context = ExecutionContext(task_id=rid, trace_id=rid, workspace_root=folder, max_steps=config["max_calls"],
                                   max_model_calls=config["max_calls"],
                                   deadline=datetime.now(timezone.utc)+timedelta(seconds=config["deadline"]))
        gate = HumanGate(context, data)
        dispatch = gate.gateway.dispatch
        gate.gateway.dispatch = lambda request: trace.dispatch(dispatch, request)
        resume = json.loads(run["resume_json"] or "null")
        with closing(connect(folder, "checkpoints")) as db:
            graph = build_pev(ObservedModel(self.model(dict(run)), trace, "主模型"),
                              ObservedModel(OfflineAuditor(), trace, "审计模型"), context, SqliteSaver(db),
                              gate=gate, observer=trace, inquiry=run["task_kind"] != "audit_revision")
            if resume:
                with transaction(folder) as host:
                    version = host.execute("SELECT approval_version FROM pending_actions WHERE task_id=? AND action_id=?",
                                           (rid, resume["action_id"])).fetchone()[0]
                state = decide(context, version=version, **resume)
            else:
                memory = json.dumps(json.loads(run["memory_json"]), ensure_ascii=False)
                prompt = wrap_untrusted(memory[:4000], "session") + "\n" + run["goal"]
                state = initial_pev_state(prompt, context, dict(data["manifest"], task_id=rid))
            result = run_loop(graph, state, rid)
        if result.get("__interrupt__"):
            return pause(self.store, run, context, data, result["__interrupt__"][0].value)
        status = result["status"]
        if status == "completed" and run["task_kind"] == "audit_revision":
            save_delivery(folder, result)
        if self.model is Offline and run["task_kind"] == "attribution" and not resume and status == "completed":
            if not trace.outputs or not trace.outputs[-1].ok:
                status = "failed"
            else:
                # 历史统计文件可留在会话内，验证必须绑定这次执行的目录。
                output = trace.outputs[-1].data["output_relative_path"]
                verify_attribution_outputs(folder, output)
        outcome = result.get("outcome", {}).get("status")
        if outcome and outcome not in ("committed", "answered", "rejected"):
            status = "failed"
        if status not in TERMINAL:
            status = "failed"
        artifacts = files(folder, trace.step)
        with self.store.open(True) as db:
            if resume and resume["decision"] == "approve":
                key = resume["action_id"]
                card = get_card(db, key)
                card.update(status={"committed": "consumed", "expired": "expired"}.get(outcome, "superseded"))
                db.execute("UPDATE cards SET body=? WHERE id=?", (json.dumps(card), key))
                emit(db, rid, "approval.resolved", card)
            for item in artifacts:
                emit(db, rid, "artifact.created", item, source="artifact:" + item["artifact_id"])
            finish(db, rid, status, clean(result.get("final_answer", "")))
