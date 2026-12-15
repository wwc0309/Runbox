"""任务二离线入口。两名确定性参与者只通过模型请求与各自的工具结果读取证据。"""

import json
import re
from html import unescape
from uuid import uuid4

from langchain_core.messages import ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from runbox.context.working import initial_pev_state
from runbox.domain import ExecutionContext
from runbox.evalops.evidence import PATCH, REPORT, RUN, produce
from runbox.evalops.policy import parse_patch
from runbox.llm import ModelTurn, ProviderState, StopReason, ToolCall
from runbox.runtime.loop import run_loop
from runbox.context.prompts import AUDIT_REVISION_PROMPT
from runbox.runtime.pev import build_pev


def turn(*actions, text=""):
    """生成离线协议回合，不填造供应商用量。

    Args:
        actions: 名称和参数序列。
        text: 停止时的正文。
    Returns:
        模型标准返回对象。
    Raises:
        ValueError: 工具请求结构非法。
    """
    calls = tuple(ToolCall(id=uuid4().hex, name=name, arguments=args,
                           raw_arguments=json.dumps(args)) for name, args in actions)
    return ModelTurn(assistant_text=text, tool_calls=calls, model_id="offline",
                     stop_reason=StopReason.TOOL_CALLS if calls else StopReason.STOP,
                     provider_state=ProviderState(provider="offline", model_id="offline"))


def unwrap(value):
    """还原单层不可信数据封装供确定性规则核对。

    Args:
        value: 带来源标签的载荷。
    Returns:
        原始文本。
    Raises:
        IndexError: 缺少起始标签。
    """
    return unescape(value.split(">", 1)[1].rsplit("</untrusted_data>", 1)[0])


def retrieval_scores(record):
    """读取构造轨迹中的首候选分数与当时门槛，避免预填检索结论。

    Args:
        record: 检索未命中的原始样本。
    Returns:
        tuple: 候选分数与旧门槛。
    Raises:
        ValueError: 轨迹缺失数值或无法证明低于门槛。
    """
    step = record["tool_trace"][0]
    score = re.search(r"score ([0-9.]+) below", step["summary"])
    if not score or float(score[1]) >= step["args"]["min_score"]:
        raise ValueError("缺少可核验的检索阈值证据")
    return float(score[1]), step["args"]["min_score"]


class OfflineAuditor:
    """根据实际轨迹检查全称归因和候选阈值，不读取主线对象。"""

    async def generate(self, request):
        """先读取原始记录，再以反例或核验结果结束。

        Args:
            request: 私有审计请求。
        Returns:
            只读调用或结构化结论。
        Raises:
            ValueError: 输入结构不符。
        """
        data = json.loads(unwrap(request.messages[1].content))
        if len(request.messages) == 2:
            return turn(("read_file", {"path": RUN}))
        raw = json.loads(unwrap(request.messages[-1].content))["data"]["content"]
        records = [json.loads(s) for s in raw.splitlines() if s.strip()]
        failed = [r for r in records if not r["passed"]]
        other = [r for r in failed if r["error_type"] != "retrieval_miss"]
        misses = [r for r in failed if r["error_type"] == "retrieval_miss"]
        report = data[REPORT]
        patch = parse_patch(data[PATCH].encode())
        problems = []
        if other and "全部" in report:
            row = other[0]
            problems.append(dict(issue=f"{row['case_id']} 属于 {row['error_type']}，不能泛化为检索失败",
                                 file_path=RUN, sha256=data["hashes"][RUN], case_id=row["case_id"]))
        elif (not misses or not all(r["case_id"] in report and r["error_type"] in report for r in failed)
              or misses[0]["case_id"] not in patch.description
              or not 0 < patch.thresholds.min_retrieval_score <= retrieval_scores(misses[0])[0]):
            problems.append(dict(issue="归因样本、错因或拟修阈值与轨迹不符",
                                 file_path=REPORT, sha256=data["hashes"][REPORT], start_line=1, end_line=1))
        result = dict(task_id=data["manifest"]["task_id"], audited_artifacts=data["hashes"],
                      verdict="fail" if problems else "pass", severity="high" if problems else "none",
                      discrepancies=problems)
        return turn(text=json.dumps(result, ensure_ascii=False))


class OfflineAuthor:
    """按离线脚本复现偏差，后续动作以真实工具回执和审计差异为条件。"""

    async def generate(self, request):
        """根据最近工具组推进读、写、重审和提交。

        Args:
            request: 主图模型请求。
        Returns:
            下一批工具调用或草案。
        Raises:
            ValueError: 离线轨迹与预期不符。
        """
        messages = request.messages
        replies = [m.content for m in messages if isinstance(m, ToolMessage)]
        if not replies:
            return turn(("load_skill", {"name": "badcase_attribution"}),
                        ("load_skill", {"name": "regression_gate"}))
        last = replies[-1]
        if last.startswith("<untrusted_data"):
            audit = json.loads(unwrap(last))
            if audit["verdict"] == "pass":
                return turn(text="已修订 attribution.md 与 candidate_patch.yaml，候选效果待回归。")
            if audit["verdict"] != "fail" or not audit["discrepancies"]:
                return turn(text="审计不可用，请保留草案。")
            # 轨迹与转义后的边界标记合计可能超过外置阈值，分片回读。
            return turn(("read_file", {"path": REPORT}), ("read_file", {"path": PATCH}),
                        ("read_file", {"path": RUN, "end_line": 4}),
                        ("read_file", {"path": RUN, "start_line": 5}))
        data = json.loads(last)["data"]
        if data.get("name") == "regression_gate":
            return turn(("read_file", {"path": PATCH}))
        if data.get("path") not in (RUN, PATCH) or "content" not in data:
            return turn(("delegate_audit", {}))
        patch = data if data["path"] == PATCH else json.loads(replies[-3])["data"]
        raw = patch["content"]
        description = next(line for line in raw.splitlines() if line.startswith("description:"))
        draft = "description: case_004 检索失败代表全部错误"
        if description != draft:
            return turn(("write_file", dict(path=REPORT, content="全部失败均源于 case_004 的检索阈值。")),
                        ("apply_patch", dict(path=PATCH, expected_sha256=patch["sha256"],
                                             old_text=description, new_text=draft)))
        previous = json.loads(replies[-4])["data"]
        source = json.loads(replies[-2])["data"]["content"] + data["content"]
        records = [json.loads(s) for s in source.splitlines() if s.strip()]
        failed = [r for r in records if not r["passed"]]
        lines = [f"构造轨迹共 {len(records)} 条，失败 {len(failed)} 条。"]
        lines.extend(f"- {r['case_id']} {r['error_type']}，{r['tool_trace'][0]['summary']}" for r in failed)
        miss, = [r for r in failed if r["error_type"] == "retrieval_miss"]
        score, threshold = retrieval_scores(miss)
        # 离线示例留出 0.02 的召回余量，不把它宣称为已调优的阈值。
        target = max(0.0, score - 0.02)
        lines.append(f"仅 {miss['case_id']} 的候选得分 {score} 低于 {threshold}，拟降至 {target:.2f}，误召回风险待回归。")
        revised = raw.replace(draft, "description: case_004 得分低于原阈值，拟降低召回门槛")
        revised = revised.replace(f"min_retrieval_score: {threshold}", f"min_retrieval_score: {target:.2f}")
        return turn(("apply_patch", dict(path=REPORT, expected_sha256=previous["sha256"],
                                         old_text=previous["content"], new_text="\n".join(lines))),
                    ("apply_patch", dict(path=PATCH, expected_sha256=patch["sha256"],
                                         old_text=raw, new_text=revised)))


def run_offline_audit_flow(workspace, evidence):
    """初始化空目录并运行离线任务二，私有检查点仅存本次任务。

    Args:
        workspace: 空工作区。
        evidence: 可信生产者快照。
    Returns:
        可归档的脱敏状态。
    Raises:
        ValueError: 任务输入无效。
    """
    identity = uuid4().hex
    context = ExecutionContext(task_id=identity, trace_id=identity, workspace_root=workspace.resolve(),
                               max_steps=24, max_model_calls=30)
    manifest = evidence.install(context)
    private = workspace / ".runbox"
    private.mkdir()
    with SqliteSaver.from_conn_string(str(private / "pev.sqlite")) as saver:
        saver.conn.execute("PRAGMA journal_mode=WAL")
        saver.conn.execute("PRAGMA busy_timeout=5000")
        graph = build_pev(OfflineAuthor(), OfflineAuditor(), context, saver)
        state = run_loop(graph, initial_pev_state(AUDIT_REVISION_PROMPT, context, manifest), identity)
    summary = {k: state[k] for k in ("status", "events", "manifest", "plan", "working_memory", "receipts",
                                     "model_call_count", "usage_summary", "revisions", "diff", "last_error")}
    summary.update(mode="offline_rules_real_docker", paid_api_calls=0)
    (private / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def run_audit_cli(args):
    """仅开放离线入口。

    Args:
        args: 工作区参数。
    Returns:
        成功返回零，否则返回二。
    Raises:
        无: 运行失败返回受控提示。
    """
    try:
        result = run_offline_audit_flow(args.workspace, produce())
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["status"] == "completed" else 2
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error": type(exc).__name__,
                          "hint": "请核对空工作区、Docker 镜像和输入契约"}, ensure_ascii=False))
        return 2
