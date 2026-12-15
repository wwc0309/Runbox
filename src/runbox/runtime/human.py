"""审批和澄清共用的三节点状态机，模型消息与宿主决策物理分离。"""

import json
import time
from uuid import uuid4

from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from runbox.context.boundaries import wrap_untrusted
from runbox.context.working import PEVState
from runbox.domain import ToolSpec
from runbox.llm import atomic_message_groups
from runbox.mcp.client import Gateway
from runbox.runtime.evalops_tools import require_node, evalops_tools_registry
from runbox.runtime.tools import context_error
from runbox.security.approval import READ, WRITE, Query, Request, Selection, freeze
from runbox.storage.database import cancelled, transaction


class InteractiveState(PEVState, total=False):
    """检查点仅存展示摘要和宿主引用，绝不存入签名。"""

    pending: dict
    decision_ref: str
    question: str
    outcome: dict
    initial_artifacts: dict
    modified: bool


def interactive_registry(gateway, executor=None):
    """组合原九工具并隔离受控写权限。

    Args:
        gateway: 宿主协议客户端。
        executor: 沙箱实例。
    Returns:
        完整十一工具注册表。
    Raises:
        ValueError: 重名或契约不符。
    """
    registry = evalops_tools_registry(executor)
    registry.track_actions = True
    registry.allowed_permissions = registry.allowed_permissions.union({"registry_write"})

    def history(args, context):
        """仅向模型展示隔离后的实验结果。

        Args:
            args: 查询条件。
            context: 当前任务。
        Returns:
            受隔离的台账文本。
        Raises:
            ConnectionError: 重连失败。
        """
        return {"history": wrap_untrusted(json.dumps(gateway.read(args.idempotency_key)), READ)}

    registry.register(ToolSpec(name=READ, description="通过跨进程 MCP 只读查询已落库的实验台账及基线对比；可按 idempotency_key 核对结果，返回受不可信边界保护",
                               parameters=Query.model_json_schema()), Query, history)
    registry.register(ToolSpec(name=WRITE, description="单独提请人工结构化审批并通过跨进程 MCP 执行受控回归；必须单独调用且依赖最新同版 pass 审计，口头同意无效",
                               approval_policy="require_approval", permission="registry_write",
                               parameters=Selection.model_json_schema()), Selection, require_node)
    return registry


def decide(context, action_id, version, decision, answer=""):
    """通过可信入口对指定版本做一次条件决策。

    Args:
        context: 绑定的任务。
        action_id: 审批单或提问标识。
        version: 展示版本。
        decision: 结构化操作。
        answer: 仅澄清可用的回复。
    Returns:
        供原线程恢复的命令。
    Raises:
        ValueError: 版本失效、重复或类型不匹配。
    """
    if decision == "answer" and answer.strip() and len(answer) <= 4000:
        kind, status = "question", "answered"
    elif decision in ("approve", "reject") and not answer:
        kind, status = "approval", "approved" if decision == "approve" else "rejected"
    else:
        raise ValueError("决策类型与内容不符")
    ref = uuid4().hex
    with transaction(context.workspace_root, write=True) as db:
        changed = db.execute("""UPDATE pending_actions SET status=?,decision_ref=?,answer=?
            WHERE task_id=? AND action_id=? AND approval_version=? AND kind=? AND status='pending'""",
            (status, ref, answer, context.task_id, action_id, version, kind))
        if changed.rowcount != 1:
            raise ValueError("重复决策或已失效")
    return Command(resume=ref)


def pair(state, outcome):
    """按原调用顺序一次补齐工具消息。

    Args:
        state: 中断前状态。
        outcome: 已脱敏的终态或待核结果。
    Returns:
        完整消息与结果。
    Raises:
        ValueError: 原消息不满足配对契约。
    """
    messages = list(state["messages"])
    for call in messages[-1].tool_calls:
        messages.append(ToolMessage(tool_call_id=call["id"],
            status="success" if outcome.get("status") == "committed" else "error",
            content=wrap_untrusted(json.dumps(outcome, ensure_ascii=False), WRITE)))
    atomic_message_groups(messages)
    return dict(messages=messages, outcome=outcome, pending={}, decision_ref="", status="running")


class HumanGate:
    """绑定可信上轮证据、任务工作区和短连接客户端。"""

    def __init__(self, context, evidence=None, gateway=None):
        """注入图外依赖。

        Args:
            context: 任务边界。
            evidence: 已验收的交付事实。
            gateway: 可替换的连接实例。
        Returns:
            无返回值。
        Raises:
            无主动异常。
        """
        self.context = context
        self.root, self.task = context.workspace_root, context.task_id
        self.evidence = evidence
        self.gateway = gateway or Gateway(self.root)

    def prepare(self, state):
        """在任何写入前拒绝混批并冻结审批对象。

        Args:
            state: 工具调用或澄清提问。
        Returns:
            可重入的展示摘要或整批错误。
        Raises:
            ValueError: 非法提问。
        """
        question = state.get("question")
        kind = "question" if question else "approval"
        if question:
            call_id = "question:" + str(state.get("step_count", 0))
            summary, payload = {"question": wrap_untrusted(question[:2000], "agent")}, {}
        else:
            calls = state["messages"][-1].tool_calls
            try:
                if len(calls) != 1 or calls[0]["name"] != WRITE or context_error(self.context):
                    raise ValueError("审批必须单独发起")
                call_id = calls[0]["id"]
                selection = Selection.model_validate(calls[0]["args"])
                payload, summary = freeze(self.context, self.evidence, selection)
            except (KeyError, ValueError, TypeError, OSError):
                return pair(state, {"status": "invalid", "hint": "请单独提交有效参数和同版审计交付"})
        with transaction(self.root, write=True) as db:
            if cancelled(db, self.task):
                return ({"pending": {}, "status": "cancelled"} if question else
                        pair(state, {"status": "cancelled"}))
            old = db.execute("SELECT * FROM pending_actions WHERE task_id=? AND call_id=?",
                             (self.task, call_id)).fetchone()
            if old:
                return {"pending": json.loads(old["summary"])}
            version = db.execute("SELECT coalesce(max(approval_version),0)+1 FROM pending_actions WHERE task_id=?",
                                 (self.task,)).fetchone()[0]
            identity = uuid4().hex
            expiry = int(time.time()) + 1800
            summary.update(kind=kind, action_id=identity, approval_version=version,
                           task_id=self.task, expires_at=expiry)
            db.execute("""INSERT INTO pending_actions VALUES(?,?,?,?,?,?,?,'pending',?,NULL,NULL,NULL)""",
                       (identity, self.task, version, kind, call_id, json.dumps(summary),
                        json.dumps(payload), expiry))
        return {"pending": summary}

    def wait(self, state):
        """仅展示已登记摘要，中断不进入同步工具异常处理。

        Args:
            state: 挂起动作。
        Returns:
            宿主回复引用。
        Raises:
            GraphInterrupt: 等待人工输入。
        """
        return {"decision_ref": interrupt(state["pending"])}

    def dispatch(self, state):
        """重查版本与原件，条件认领后即时签发或只对账。

        Args:
            state: 恢复后的图状态。
        Returns:
            配对结果或澄清回复。
        Raises:
            ValueError: 决策引用伪造。
        """
        pending = state["pending"]
        key = pending["action_id"]
        with transaction(self.root) as db:
            row = db.execute("SELECT * FROM pending_actions WHERE task_id=? AND action_id=?",
                             (self.task, key)).fetchone()
        if (not row or not row["decision_ref"] or row["decision_ref"] != state["decision_ref"]
                or json.loads(row["summary"]) != pending):
            raise ValueError("未登记的决策引用")
        status = row["status"]
        if row["result"]:
            return pair(state, json.loads(row["result"]))
        stale = False
        if status == "approved":
            try:
                selection = Selection.model_validate(state["messages"][-1].tool_calls[0]["args"])
                payload, fresh = freeze(self.context, self.evidence, selection)
                stale = payload != json.loads(row["payload"]) or fresh["args"] != pending["args"]
            except (KeyError, ValueError, TypeError, OSError):
                stale = True
        with transaction(self.root, write=True) as db:
            if status in ("approved", "answered"):
                if cancelled(db, self.task) or context_error(self.context):
                    status = "cancelled"
                elif time.time() >= row["expires_at"]:
                    status = "expired"
                elif stale:
                    status = "superseded"
                elif status == "approved":
                    status = "dispatching"
                updated = db.execute("""UPDATE pending_actions SET status=? WHERE action_id=?
                    AND status=? AND approval_version=? AND decision_ref=?""",
                    (status, key, row["status"], pending["approval_version"], row["decision_ref"]))
                if not updated.rowcount:
                    status = "cancelled" if cancelled(db, self.task) else "unknown"
        if row["kind"] == "question":
            messages = list(state["messages"])
            if status == "answered":
                messages.append(HumanMessage(content=row["answer"]))
            return dict(messages=messages, question="", pending={}, decision_ref="",
                        outcome={"status": status}, status="running" if status == "answered" else status)
        outcome = {"status": status}
        if status == "dispatching":
            request = Request(task_id=self.task, approval_version=row["approval_version"],
                              idempotency_key=key, args=pending["args"])
            # 派发之后但检查点之前崩溃，恢复时仅按原键查账。
            outcome = (self.gateway.dispatch(request) if row["status"] == "approved"
                       else self.gateway.reconcile(request))
            outcome.setdefault("status", "failed")
            if outcome["status"] != "committed":
                outcome.setdefault("hint", "请按原键查阅台账及审批状态，勿重复触发")
            with transaction(self.root, write=True) as db:
                db.execute("UPDATE pending_actions SET status=?,result=? WHERE action_id=? AND status='dispatching'",
                           (outcome["status"], json.dumps(outcome), key))
        return pair(state, outcome)

    def attach(self, graph, destination, observer=None):
        """在主图或独立命令图上复用同一中断协议。

        Args:
            graph: 待编译状态图。
            destination: 配对后的目的节点。
            observer: 可选的运行区间采集器。
        Returns:
            无返回值。
        Raises:
            ValueError: 节点名冲突。
        """
        graph.add_node("prepare", observer.node("prepare", self.prepare) if observer else self.prepare)
        graph.add_node("wait", self.wait)
        graph.add_node("dispatch", observer.node("dispatch", self.dispatch) if observer else self.dispatch)
        graph.add_conditional_edges("prepare", lambda s: "wait" if s.get("pending") else (
            END if s.get("status") == "cancelled" or s.get("outcome", {}).get("status") == "cancelled"
            else destination))
        graph.add_edge("wait", "dispatch")
        if destination == END:
            graph.add_edge("dispatch", END)
        else:
            graph.add_conditional_edges("dispatch", lambda s: END if (
                s["status"] != "running" or s["outcome"]["status"] == "cancelled") else destination)

    def compile(self, saver):
        """构建命令行的最小同步恢复图。

        Args:
            saver: 同库检查点。
        Returns:
            已编译的三节点图。
        Raises:
            ValueError: 图不完整。
        """
        graph = StateGraph(InteractiveState)
        self.attach(graph, END)
        graph.add_edge(START, "prepare")
        return graph.compile(checkpointer=saver)
