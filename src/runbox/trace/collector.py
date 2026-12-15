"""记录真实调用区间，只从领域对象选取允许公开的字段。"""

import json
import time
from contextlib import contextmanager

from langchain_core.messages import HumanMessage, ToolMessage

from runbox.llm import atomic_message_groups
from runbox.security.approval import READ, WRITE
from runbox.server.views import audit, registry
from runbox.skills.loader import metadata
from runbox.storage.database import cancelled
from runbox.storage.events import clean, emit, row, uid, usage
from runbox.storage.turns import inject, phase


def sandbox(tool, result, run_id):
    """区分执行和取证，非零退出回执可被成功查到。

    Args:
        tool: 工具名称。
        result: 执行结果。
        run_id: 运行编号。
    Returns:
        白名单属性和本次调用的错误码。
    Raises:
        无主动异常。
    """
    data = result.data or {}
    code = result.error_code
    attrs = {"execution_id": data.get("run_id", run_id)}
    if tool == "get_execution":
        if data.get("status"):
            code = None
            attrs["record_status"] = data["status"]
        elif code:
            attrs["failure_origin"] = "query"
    else:
        attrs.update({k: data[k] for k in ("exit_code", "output_bytes", "output_files", "exec_mode",
                                         "script_sha256", "isolation") if k in data})
        if data.get("exit_code") == 137:
            code = "oom"
            attrs["oom_evidence"] = "suspected"
        if code:
            attrs["failure_origin"] = "execution"
    return attrs, code


def spans(db, rid):
    """读取按首次出现顺序排列的公开区间。

    Args:
        db: 已开启事务的数据库连接。
        rid: 当前运行号。
    Returns:
        父子区间列表。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    return [public(item) for item in db.execute("SELECT * FROM trace_spans WHERE run_id=? ORDER BY seq", (rid,))]


def public(item):
    """将持久记录映射为前端 Span。

    Args:
        item: 当前记录。
    Returns:
        可发布的时间区间。
    Raises:
        无主动异常。
    """
    data = dict(id=item["span_id"], kind=item["kind"], name=item["name"], start=item["started_at"],
                seq=item["seq"], attrs=json.loads(item["attrs_json"]))
    if item["parent_span_id"]:
        data.update(parent=item["parent_span_id"])
    if item["ended_at"] is not None:
        data.update(end=item["ended_at"])
    return data


class Collector:
    """单执行者独占的调用栈，跨恢复沿用相同运行身份。"""

    def __init__(self, store, run):
        """绑定一次认领及其持久计数。

        Args:
            store: 宿主存储。
            run: 持久运行投影。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.store, self.rid, self.sid = store, run["run_id"], run["session_id"]
        self.stack = []
        self.step = run["steps"]
        self.summary = json.loads(run["usage_json"])
        self.outputs = []

    def event(self, kind, payload):
        """提交独立进度通知，取消后停止发布业务数据。

        Args:
            kind: 业务类型。
            payload: 公开载荷。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        with self.store.open(True) as db:
            if not cancelled(db, self.rid):
                emit(db, self.rid, kind, payload)

    @contextmanager
    def span(self, kind, name):
        """在耗时动作前后分两次提交，异常只记录受控分类。

        Args:
            kind: 业务类型。
            name: 当前操作名称。
        Returns:
            可追加公开属性的字典。
        Raises:
            Exception: 原始错误交给图处理。
        """
        key = uid()
        start = time.time_ns() // 1000000
        parent = self.stack[-1] if self.stack else None
        with self.store.open(True) as db:
            if cancelled(db, self.rid):
                raise InterruptedError()
            seq = db.execute("SELECT coalesce(max(seq),0)+1 FROM run_events WHERE run_id=?", (self.rid,)).fetchone()[0]
            db.execute("""INSERT INTO trace_spans VALUES(?,?,?,?,?,?,?,'running',?,NULL,NULL,'{}',NULL,NULL,?)""",
                       (key, parent, self.rid, self.rid, self.sid, kind, name, start, seq))
            emit(db, self.rid, "span.opened", public(db.execute("SELECT * FROM trace_spans WHERE span_id=?", (key,)).fetchone()))
        attrs = {}
        self.stack.append(key)
        try:
            yield attrs
        except Exception:
            attrs["error_code"] = "interrupted" if self.stopped() else "call_failed"
            raise
        finally:
            self.stack.pop()
            end = max(start, time.time_ns() // 1000000)
            error = attrs.get("error_code")
            attrs.update(duration_ms=end-start, status="failed" if error else "completed")
            with self.store.open(True) as db:
                db.execute("""UPDATE trace_spans SET status=?,ended_at=?,duration_ms=?,attrs_json=?,error_code=?,
                           error_message=? WHERE span_id=?""", (attrs["status"], end, end-start, json.dumps(attrs),
                                                               error, "调用失败" if error else None, key))
                emit(db, self.rid, "span.closed", public(db.execute("SELECT * FROM trace_spans WHERE span_id=?", (key,)).fetchone()))

    def stopped(self):
        """检查持久化取消状态。

        Args:
            无。
        Returns:
            是否已取消。
        Raises:
            无主动异常。
        """
        with self.store.open() as db:
            return cancelled(db, self.rid)

    def before(self, state):
        """在压缩和构建请求之前校验原子工具组，避免半组注入。

        Args:
            state: 图状态。
        Returns:
            安全点后的状态。
        Raises:
            无主动异常。
        """
        messages = list(state["messages"])
        atomic_message_groups(messages)
        with self.store.open(True) as db:
            if cancelled(db, self.rid):
                raise InterruptedError()
            phase(db, self.rid, "execute")
            if messages and isinstance(messages[-1], ToolMessage):
                for text in inject(db, self.rid, messages[-1].tool_call_id):
                    messages.append(HumanMessage(content=text))
        return dict(state, messages=messages)

    def node(self, name, fn):
        """包装计划、验证、委派及审批节点，保留图的原始状态更新。

        Args:
            name: 当前操作名称。
            fn: 待执行的回调。
        Returns:
            节点函数。
        Raises:
            无主动异常。
        """
        def observed(state):
            """采集非模型节点的边界与领域输出。

            Args:
                state: 图状态。
            Returns:
                图增量。
            Raises:
                Exception: 节点自身错误。
            """
            if name == "execute":
                result = fn(self.before(state))
                for change in result.get("events", [])[len(state["events"]):]:
                    event = change["kind"]
                    if event in ("model_retry", "format_correction"):
                        self.event("notice", dict(kind="retry" if event == "model_retry" else "truncation_fix",
                                                  text="已触发受控重试或格式纠正。"))
                    if event in ("proactive_compression", "reactive_overflow"):
                        self.event("context.compressed", dict(groups=[], saved=0,
                            mode="主动" if event == "proactive_compression" else "兜底重发",
                            summaries=[f"已移出 {change['removed_messages']} 条消息，未计量节省量。"]))
                return result
            kind = {"verify": "plan", "prepare": "approval", "dispatch": "approval"}.get(name, name)
            with self.store.open(True) as db:
                phase(db, self.rid, name if name in ("verify", "audit", "plan") else "approval")
            with self.span(kind, name) as attrs:
                if name == "audit":
                    delegation = state["messages"][-1].tool_calls[0]["id"]
                    self.event("audit.started", {"delegation_id": delegation})
                result = fn(state)
                if name == "audit" and result.get("audit_report"):
                    receipts = result["receipts"]
                    item = receipts[result["working_memory"]["audit_version"]]
                    attrs["verdict"] = item["report"]["verdict"]
                    self.event("audit.report", dict(audit(item, len(receipts)), delegation_id=delegation))
                if name == "verify":
                    ok = result["status"] == "completed"
                    attrs["verified"] = ok
                    self.event("verify.result", {"checks": [["交付校验", ok]]})
                if result.get("plan"):
                    steps = [dict(step_id=i, goal=x["goal"], status=x["status"],
                                  revision_count=x["revision_count"], evidence_refs=[])
                             for i, x in enumerate(result["plan"]["steps"], 1)]
                    self.event("plan.updated", {"steps": steps})
                return result
        return observed

    def tool(self, fn, call, context):
        """按工具边界采集子区间，排除原始脚本、日志和参数。

        Args:
            fn: 待执行的回调。
            call: 工具调用标识。
            context: 当前任务上下文。
        Returns:
            工具原始结果。
        Raises:
            Exception: 工具异常。
        """
        name = call.name
        info = dict(id=call.id, tool=name, args={}, ms=0, summary="调用工具")
        start = time.monotonic()
        self.event("tool.started", info)
        with self.span("tool", name) as attrs:
            if name in ("run_python", "get_execution"):
                with self.span("sandbox", name) as child:
                    result = fn(call, context)
                    values, code = sandbox(name, result, call.arguments.get("run_id"))
                    child.update(values, error_code=code)
                    if name == "run_python":
                        self.outputs.append(result)
                        data = result.data or {}
                        self.event("sandbox.exec", dict(info, ok=result.ok, status=data.get("status", "FAILED"),
                            exec_mode=data.get("exec_mode", "docker"), isolation=data.get("isolation", "restricted_docker"),
                            exit_code=data.get("exit_code", -1), output_files=data.get("output_files", 0),
                            script_sha256=data.get("script_sha256", ""), digest=data.get("run_id", "")))
            elif name == READ:
                with self.span("mcp", name) as child:
                    result = fn(call, context)
                    child.update(error_code=result.error_code)
            else:
                result = fn(call, context)
            attrs.update(error_code=code if name == "get_execution" else result.error_code)
            if name == "load_skill" and result.ok:
                skill = metadata(call.arguments["name"])
                self.event("skill.loaded", dict(name=skill.name, version=skill.version, summary=skill.summary,
                           required_tools=list(skill.required_tools), path=f"skills/{skill.name}/SKILL.md"))
            self.event("tool.finished", dict(info, ok=result.ok, error_code=result.error_code,
                       ms=int((time.monotonic()-start)*1000), summary="已完成" if result.ok else "工具返回错误"))
            return result

    def dispatch(self, fn, request):
        """仅记录 MCP 公开业务键，签名和传输留在原网关内。

        Args:
            fn: 待执行的回调。
            request: 请求对象。
        Returns:
            实验回执。
        Raises:
            无主动异常。
        """
        with self.span("mcp", WRITE) as attrs:
            result = fn(request)
            ok = result["status"] == "committed"
            if not ok:
                attrs["error_code"] = "unconfirmed"
            key = request.idempotency_key
            self.event("mcp.call", dict(id=key, tool=WRITE, args={}, summary="离线配对回归", ms=0,
                                       ok=ok, idempotency_key=key, write=True))
            if ok:
                self.event("gate.result", registry(result))
            return result


class ObservedModel:
    """仅观察归一化用量，非流式调用没有可测的首字延迟。"""

    def __init__(self, adapter, trace, name):
        """绑定主模型或独立审计模型。

        Args:
            adapter: 离线模型适配器。
            trace: 运行采集器。
            name: 当前操作名称。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.adapter, self.trace, self.name = adapter, trace, name

    async def generate(self, request):
        """逐次累计实际调用用量，绝不序列化模型私有状态。

        Args:
            request: 请求对象。
        Returns:
            原模型回合。
        Raises:
            Exception: 模型故障交给原重试策略。
        """
        trace = self.trace
        with trace.span("llm", self.name) as attrs:
            key = trace.stack[-1]
            attrs.update(ttft_ms=None, ttft_observed=False)
            trace.step += 1
            with trace.store.open(True) as db:
                db.execute("UPDATE runs SET steps=? WHERE run_id=?", (trace.step, trace.rid))
                emit(db, trace.rid, "model.started", dict(id=key, step=trace.step))
            turn = await self.adapter.generate(request)
            counts = usage(turn.usage.model_dump())
            attrs.update(counts)
            if turn.assistant_text and self.name == "主模型":
                trace.event("model.delta", dict(id=key, text=clean(turn.assistant_text)))
            with trace.store.open(True) as db:
                total = json.loads(row(db, trace.sid, True)["total_usage_json"]) if trace.sid else {}
                for field, count in counts.items():
                    if count is not None:
                        trace.summary[field] = (trace.summary[field] or 0) + count
                        total[field] = (total.get(field) or 0) + count
                db.execute("UPDATE runs SET usage_json=? WHERE run_id=?", (json.dumps(trace.summary), trace.rid))
                if trace.sid:
                    db.execute("UPDATE sessions SET total_usage_json=? WHERE session_id=?", (json.dumps(total), trace.sid))
                # 旧 UI 的数值字段以 0 表示不可用，真实观测口径以 Span 为准。
                emit(db, trace.rid, "model.completed", dict(id=key, ttft=0, usage=counts))
                emit(db, trace.rid, "usage.updated", trace.summary)
            return turn
