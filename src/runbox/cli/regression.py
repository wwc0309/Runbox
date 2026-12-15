"""离线回归审批、澄清、取消与恢复命令，工作区显式指定。"""

import argparse
import json
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from runbox.domain import ExecutionContext
from runbox.evalops.evidence import PATCH, REPORT
from runbox.runtime.human import HumanGate, decide
from runbox.security.approval import WRITE
from runbox.storage.database import cancel, connect, transaction
from runbox.workspace.files import write_bytes


def execute_regression_cli(options):
    """在独立进程打开原线程，凭宿主引用恢复。

    Args:
        options: 已解析的命令行。
    Returns:
        脱敏展示或最终结果。
    Raises:
        ValueError: 缺少原线程、重复初始化或无效决策。
    """
    root = options.workspace.resolve()
    root.mkdir(parents=True, exist_ok=True)
    task = options.task
    context = ExecutionContext(task_id=task, workspace_root=root, trace_id=task)
    operation = options.operation
    if operation != "start" and (options.import_baseline or options.budget is not None):
        raise ValueError("审批后不可变更已冻结的参数")
    if options.budget is None:
        options.budget = 50
    if operation == "reconcile":
        from runbox.sandbox.recovery import recover
        return {"runs": recover(context)}
    if operation == "registry":
        from runbox.mcp.client import Gateway
        return Gateway(root).read(options.action)
    if operation == "cancel":
        cancel(root, task)
    archive = Path(__file__).resolve().parents[3] / "evidence/stage04/task2"
    # 可信回执来自受保护的上轮归档，禁止从模型可写目录读取授权依据。
    evidence = json.loads((archive / "result.json").read_text(encoding="utf-8"))
    config = {"configurable": {"thread_id": task}}
    with closing(connect(root, "checkpoints")) as db:
        graph = HumanGate(context, evidence).compile(SqliteSaver(db))
        current = graph.get_state(config)
        if operation in ("start", "ask"):
            if current.values:
                raise ValueError("请恢复原线程或使用新任务标识")
            if operation == "start":
                if options.import_baseline:
                    for name in (*evidence["manifest"]["sha256"], PATCH, REPORT):
                        if (root / name).exists():
                            raise ValueError("请使用空工作区导入")
                    for name in (*evidence["manifest"]["sha256"], PATCH, REPORT):
                        write_bytes(root, name, (archive / name).read_bytes())
                call = dict(name=WRITE, args={"budget_limit": options.budget}, id=uuid4().hex)
                data = {"messages": [HumanMessage(content="核验候选回归"),
                                     AIMessage(content="", tool_calls=[call])]}
            else:
                if not options.text.strip():
                    raise ValueError("缺少澄清问题")
                data = {"question": options.text, "messages": [AIMessage(content=options.text)]}
        elif operation in ("approve", "reject", "answer"):
            data = decide(context, options.action, options.version, operation, options.text)
        elif current.next == ("wait",):
            pending = current.values["pending"]
            with transaction(root) as host:
                ref = host.execute("SELECT decision_ref FROM pending_actions WHERE action_id=?",
                                   (pending["action_id"],)).fetchone()[0]
            if not ref:
                return pending
            data = Command(resume=ref)
        elif current.next:
            data = None
        else:
            return current.values.get("outcome", {"status": "cancelled" if operation == "cancel" else "missing"})
        result = graph.invoke(data, config, durability="sync")
        if result.get("__interrupt__"):
            return result["__interrupt__"][0].value
        outcome = result["outcome"]
        if outcome["status"] == "answered":
            outcome = dict(outcome, reply=result["messages"][-1].content)
        return outcome


def regression_main(argv=None):
    """接收显式结构化操作并输出无凭证结果。

    Args:
        argv: 显式参数，默认读取进程参数。
    Returns:
        无返回值。
    Raises:
        SystemExit: 参数错误或动作被拒绝。
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["start", "ask", "approve", "reject", "answer",
                                            "resume", "cancel", "reconcile", "registry"])
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--action")
    parser.add_argument("--version", type=int)
    parser.add_argument("--text", default="")
    parser.add_argument("--budget", type=int)
    parser.add_argument("--import-baseline", action="store_true")
    options = parser.parse_args(argv)
    try:
        print(json.dumps(execute_regression_cli(options), ensure_ascii=True), flush=True)
    except ValueError:
        parser.error("请核对版本、操作类型和原任务状态")


if __name__ == "__main__":
    regression_main()
