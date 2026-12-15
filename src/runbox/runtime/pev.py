"""显式计划、执行、独立审计和宿主终验图。"""

import json
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from runbox.audit.delegate import audit_turn
from runbox.audit.report import validate_report
from runbox.context.boundaries import wrap_untrusted
from runbox.context.prompts import SYSTEM_PREFIX
from runbox.context.working import PEVState, PlanStep, TaskPlan, WorkingMemory, current_hashes, fingerprint
from runbox.evalops.contracts import load_pipeline_cases
from runbox.evalops.evidence import BASE, FIXTURES, PATCH, REPORT, snapshot
from runbox.evalops.policy import effective_diff, parse_patch
from runbox.llm import Usage, atomic_message_groups
from runbox.runtime.loop import accumulate_usage, loop_nodes
from runbox.runtime.evalops_tools import evalops_tools_registry
from runbox.runtime.tools import context_error
from runbox.skills.loader import catalog







def account(state, receipt):
    """按宿主委派身份合并费用，重复交付不再计数。

    Args:
        state: 当前父状态。
        receipt: 子运行回执。
    Returns:
        仅含变化的图通道。
    Raises:
        ValueError: 用量结构错误。
    """
    identity = receipt["id"]
    if identity in state["receipts"]:
        return {}
    summary = state["usage_summary"]
    if receipt["usage"]:
        summary = accumulate_usage(summary, Usage.model_validate(receipt["usage"]))
    return dict(receipts={**state["receipts"], identity: receipt},
                model_call_count=state["model_call_count"] + len(receipt["attempts"]),
                usage_summary=summary)


def revision(state, changes, hint, maximum):
    """按版本计次，连续或交替重复同一问题三次即停。

    Args:
        state: 父状态。
        changes: 节点更新。
        hint: 修订指导。
        maximum: 最大修订次数。
    Returns:
        已附提示或受控终止的更新。
    Raises:
        ValueError: 工作记忆结构无效。
    """
    memory = changes["working_memory"]
    report = changes.get("audit_report", state["audit_report"])
    key = fingerprint(memory["artifacts"], report)
    # 进入正式修订轮后重置轮内写入计数，保留跨轮验证指纹。
    counts = {k: v for k, v in state["fingerprints"].items() if not k.startswith("write:")}
    counts[key] = counts.get(key, 0) + 1
    number = state["revisions"] + 1
    blocked = counts[key] >= 3 or number > maximum
    code = "no_progress" if counts[key] >= 3 else "revision_limit" if blocked else "needs_revision"
    error = {"code": code, "hint": hint}
    steps = changes["plan"]["steps"]
    steps[0].update(status="blocked" if blocked else "in_progress", revision_count=number)
    steps[2].update(status="blocked", revision_count=number)
    memory["verification"] = code
    changes.update(status="model_error" if blocked else "running", last_error=error,
                   revisions=number, fingerprints=counts, final_answer="")
    changes["messages"].append(HumanMessage(
        content=json.dumps(error, ensure_ascii=False),
        additional_kwargs={"retain_previous_group": isinstance(changes["messages"][-1], ToolMessage)},
    ))
    return changes


def verify_node(state, context, cases, maximum=6, *, inquiry=False):
    """仅允许当前字节、策略及同版独立通过回执同时成立的交付。

    Args:
        state: 待验草案。
        context: 当前任务。
        cases: 宿主冻结样本。
        maximum: 修订上限。
        inquiry: 仅宿主显式声明的探查轮可快速完成。
    Returns:
        完成状态或带中文提示的修订请求。
    Raises:
        无: 文件与契约错误转为修订。
    """
    memory = WorkingMemory.model_validate(state["working_memory"]).model_dump(mode="json")
    memory["artifacts"] = current_hashes(context, state["manifest"])
    plan = TaskPlan.model_validate(state["plan"]).model_dump(mode="json")
    changes = dict(plan=plan, working_memory=memory, messages=list(state["messages"]),
                   events=list(state["events"]), diff={})
    hint = "请恢复冻结证据，并交付非空 attribution.md 和 candidate_patch.yaml"
    try:
        if context_error(context):
            return {"status": "model_error", "last_error": {"code": context_error(context)}}
        # 仅显式探查且从未交付修改才放行，外部换版同样使快路径失效。
        if (inquiry and not state.get("modified")
                and state.get("initial_artifacts") == memory["artifacts"]):
            memory["verification"] = "read_only"
            return {**changes, "status": "completed", "last_error": None,
                    "final_answer": state["messages"][-1].content}
        files, hashes = snapshot(context, state["manifest"])
        hint = "请核对补丁版本、唯一键、类型、基线禁项、实际生效字段和 description 的样本依据"
        delta = effective_diff(parse_patch(files[BASE]), parse_patch(files[PATCH]), cases)
        hint = "请单独调用 delegate_audit 并取得当前文件同版 pass"
        report = validate_report(json.dumps(state["audit_report"]), context.task_id, files, hashes)
        receipt = state["receipts"].get(memory["audit_version"])
        if report.verdict != "pass" or not receipt or receipt["report"] != state["audit_report"]:
            raise ValueError("缺少当前委派通过记录")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        detail = str(exc).strip()
        full_hint = f"{hint}（详情：{detail}）" if detail and detail not in hint else hint
        # 即使变更发生在检查点暂停期间，也撤销活动版本，历史回执只用于追溯。
        if (state["audit_report"].get("audited_artifacts") != memory["artifacts"]
                or memory["audit_version"] not in state["receipts"]
                or hint.startswith("请恢复")):
            changes["audit_report"] = {}
            memory.update(audit_version="", verdict="")
            plan["steps"][1].update(status="pending", evidence_refs=[])
        changes["events"].append({"kind": "verify", "ok": False, "hint": full_hint})
        return revision(state, changes, full_hint, maximum)
    for step in plan["steps"]:
        step.update(status="done", evidence_refs=list(hashes.values()))
    memory.update(verification="passed", artifacts=hashes)
    changes["events"].append({"kind": "verify", "ok": True, "sha256": hashes})
    return {**changes, "status": "completed", "final_answer": state["messages"][-1].content,
            "last_error": None, "diff": delta}


def build_pev(adapter, auditor, context, checkpointer, *, engine=None, sub_max_steps=8,
              max_revisions=6, interrupt_after=None, gate=None, inquiry=False, observer=None):
    """装配独立委派分支，连接和客户端只留在闭包。

    Args:
        adapter: 主模型。
        auditor: 独立审计模型。
        context: 宿主约束。
        checkpointer: 外部检查点。
        engine: 上下文策略。
        sub_max_steps: 子调用上限。
        max_revisions: 修订限额。
        interrupt_after: 静态断点。
        gate: 可选审批及澄清服务。
        inquiry: 宿主声明的探查轮。
        observer: 可选宿主观测与安全点回调，不进入检查点。
    Returns:
        编译后的状态图。
    Raises:
        ValueError: 配置或冻结样本非法。
    """
    from runbox.runtime.human import InteractiveState, interactive_registry
    registry = interactive_registry(gate.gateway) if gate else evalops_tools_registry()
    # 用实例级包装保持旧图和并发会话隔离，不能修改全局工具注册表。
    if observer:
        execute = registry.execute
        registry.execute = lambda call, context: observer.tool(execute, call, context)
    model, tools = loop_nodes(adapter, registry, context, engine, draft=True)
    cases = load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl")
    directory = catalog()

    def plan_node(state):
        """初始化可信前缀和显式依赖计划。

        Args:
            state: 初始状态。
        Returns:
            计划与消息增量。
        Raises:
            ValueError: 检查点版本错误。
        """
        if state["state_version"] != 1 or state["manifest"]["task_id"] != context.task_id:
            raise ValueError("任务或版本不符")
        steps = [PlanStep(step_id=k, goal=v) for k, v in (
            ("draft", "归因并修改候选"), ("audit", "独立核验"), ("verify", "交付同版文件"))]
        steps[0] = steps[0].model_copy(update={"status": "in_progress"})
        prefix = SYSTEM_PREFIX + "\n技能目录 " + json.dumps(directory, ensure_ascii=False)
        memory = WorkingMemory(artifacts=current_hashes(context, state["manifest"]))
        return dict(plan=TaskPlan(steps=steps).model_dump(mode="json"),
                    messages=[SystemMessage(content=prefix), *state["messages"]],
                    initial_artifacts=memory.artifacts, modified=False,
                    working_memory=memory.model_dump(mode="json"))

    def route(state):
        """模型只能提交草案，混批请求也必须进入委派节点整批拒绝。

        Args:
            state: 最新模型输出。
        Returns:
            下一节点名称。
        Raises:
            无: 仅按状态路由。
        """
        if gate and state["status"] == "running" and any(
                call["name"] == "trigger_regression_run" for call in state["messages"][-1].tool_calls):
            return "prepare"
        if gate and state["status"] == "draft" and str(state["messages"][-1].content).startswith("澄清请求："):
            return "question_node"
        if state["status"] == "draft":
            return "verify"
        if state["status"] != "running":
            return END
        return "audit" if any(c["name"] == "delegate_audit" for c in state["messages"][-1].tool_calls) else "tools"

    def act(state):
        """执行普通工具并刷新有界工作记忆。

        Args:
            state: 含完整调用批次的状态。
        Returns:
            消息、计划与当前摘要。
        Raises:
            ValueError: 状态结构非法。
        """
        updates = tools(state)
        memory = WorkingMemory.model_validate(state["working_memory"]).model_dump(mode="json")
        plan = TaskPlan.model_validate(state["plan"]).model_dump(mode="json")
        delivered = False
        for call, reply in zip(state["messages"][-1].tool_calls, updates["messages"][len(state["messages"]):]):
            if (call["name"] in ("apply_patch", "write_file") and reply.status == "success"
                    and call["args"]["path"].casefold() in (PATCH, REPORT)):
                delivered = True
            if call["name"] == "load_skill" and reply.status == "success":
                for entry in directory:
                    if entry["name"] == call["args"]["name"]:
                        memory["skills"][entry["name"]] = entry
        hashes = current_hashes(context, state["manifest"])
        if delivered or hashes != memory["artifacts"]:
            updates["modified"] = True
            # 仅在提交版本时判断空转，分片读取本身不消耗无进展次数。
            key = "write:" + fingerprint(hashes, state["audit_report"])
            counts = dict(state["fingerprints"])
            counts[key] = counts.get(key, 0) + 1
            updates["fingerprints"] = counts
            if counts[key] >= 3:
                updates.update(status="model_error", last_error={"code": "no_progress", "hint": "请检查反复提交的版本"})
                plan["steps"][0]["status"] = "blocked"
        if hashes != memory["artifacts"]:
            # 一旦改版就清除活动回执，即使后来改回原文也必须重审。
            memory.update(artifacts=hashes, audit_version="", verdict="", verification="pending")
            updates.update(audit_report={})
            plan["steps"][1].update(status="pending", evidence_refs=[])
            plan["steps"][2].update(status="pending", evidence_refs=[])
        plan["steps"][0]["evidence_refs"] = [hashes[k] for k in (PATCH, REPORT) if k in hashes]
        return {**updates, "working_memory": memory, "plan": plan}

    def delegate(state):
        """预留一次父调用，子调用逐次回账后再决定修订。

        Args:
            state: 待委派批次。
        Returns:
            配齐工具消息的审计状态。
        Raises:
            ValueError: 计划结构非法。
        """
        messages = list(state["messages"])
        calls = messages[-1].tool_calls
        plan = TaskPlan.model_validate(state["plan"]).model_dump(mode="json")
        memory = WorkingMemory.model_validate(state["working_memory"]).model_dump(mode="json")
        memory["artifacts"] = current_hashes(context, state["manifest"])
        changes = dict(messages=messages, events=list(state["events"]), plan=plan, working_memory=memory)
        if len(calls) != 1 or calls[0]["args"]:
            for call in calls:
                messages.append(ToolMessage(content='{"hint":"委派必须单独调用且参数为空，本批未执行"}',
                                            status="error", tool_call_id=call["id"]))
            changes["events"].append({"kind": "audit_rejected"})
            return revision(state, changes, "禁止混批委派", max_revisions)
        remaining = min(context.max_model_calls - state["model_call_count"] - 1,
                        min(context.max_steps, state["max_steps"]) - state["step_count"] - 1)
        receipt = audit_turn(auditor, context, state["manifest"], uuid4().hex,
                             max(0, min(remaining, sub_max_steps)))
        changes.update(account(state, receipt))
        report = receipt["report"]
        verdict = report["verdict"]
        changes["audit_report"] = report
        memory.update(audit_version=receipt["id"], verdict=verdict, verification="pending")
        plan["steps"][0]["status"] = "done"
        plan["steps"][1].update(status="done" if verdict == "pass" else "blocked",
                                evidence_refs=[receipt["id"]], revision_count=state["revisions"])
        changes["events"].append(dict(kind="audit", verdict=verdict, id=receipt["id"],
                                      attempts=len(receipt["attempts"])))
        messages.append(ToolMessage(tool_call_id=calls[0]["id"], content=wrap_untrusted(
            json.dumps(report, ensure_ascii=False), "audit_report")))
        atomic_message_groups(messages)
        if remaining <= 0:
            return {**changes, "status": "budget_exhausted", "last_error": {"code": "audit_budget"}}
        if verdict != "pass":
            return revision(state, changes, "请核对差异和证据，修改后重新委派，审计不可用时保留草案", max_revisions)
        key = "pass:" + fingerprint(memory["artifacts"], report)
        counts = dict(state["fingerprints"])
        counts[key] = counts.get(key, 0) + 1
        changes["fingerprints"] = counts
        if counts[key] >= 3:
            plan["steps"][2]["status"] = "blocked"
            return {**changes, "status": "model_error", "last_error": {"code": "no_progress"}}
        plan["steps"][2]["status"] = "in_progress"
        return {**changes, "last_error": None}

    def question_node(state):
        """在完整模型回合后转入提问，禁止混入未配对工具组。

        Args:
            state: 已完成的模型文本。
        Returns:
            提问和运行状态。
        Raises:
            无主动异常。
        """
        return {"question": state["messages"][-1].content, "status": "running"}

    observe = observer.node if observer else lambda name, fn: fn
    graph = StateGraph(InteractiveState)
    routes = ["tools", "audit", "verify", END]
    if gate:
        gate.attach(graph, "execute", observer)
        graph.add_node("question_node", question_node)
        graph.add_edge("question_node", "prepare")
        routes.extend(["prepare", "question_node"])
    graph.add_node("plan_task", observe("plan", plan_node))
    graph.add_node("execute", observe("execute", model))
    graph.add_node("tools", act)
    graph.add_node("audit", observe("audit", delegate))
    graph.add_node("verify", observe("verify", lambda state: verify_node(state, context, cases, max_revisions, inquiry=inquiry)))
    graph.add_edge(START, "plan_task")
    graph.add_edge("plan_task", "execute")
    graph.add_conditional_edges("execute", route, routes)
    for name in ("tools", "audit", "verify"):
        graph.add_conditional_edges(name, lambda state: "execute" if state["status"] == "running" else END,
                                    ["execute", END])
    return graph.compile(checkpointer=checkpointer, interrupt_after=interrupt_after)
