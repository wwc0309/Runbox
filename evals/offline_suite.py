"""固定离线故障集。以业务场景为计数单位，复用已有进程探针及其断言。
    
从仓库根运行 python -m evals.offline_suite。仅传输用离线回放，Docker、MCP 和 SQLite 实跑。
"""

import argparse
import hashlib
import json
import re
import tempfile
import traceback
from collections import Counter
from pathlib import Path
from time import monotonic

import pytest

from runbox.cli.attribution import verify_attribution_outputs
from runbox.evalops.contracts import load_eval_run, load_candidate_patch, load_pipeline_cases
from runbox.evalops.evidence import FIXTURES, PATCH, RUN, SPEC, produce
from runbox.evalops.pipeline import DeterministicEvalPipeline, PipelineCase
from runbox.runtime import evalops_tools_registry
from runbox.sandbox.executor import RunPythonArgs, SandboxExecutor
from runbox.skills.loader import ROOT
from runbox.trace.collector import sandbox
from tests import test_server_sse_replay as web
from tests.e2e import test_mcp_approval_recovery as crash
from tests.harness_support import context
from tests.integration import test_pev_audit_loop as pev
from tests.unit import test_approval_and_mcp_contract as approval
from tests.unit import test_context_engine as memory
from tests.unit import test_evalops_policy_and_audit as policy
from tests.unit import test_sandbox_ast_and_fallback as guard
from tests.unit import test_workspace_tools as workspace

GROUPS = ("统计与口径", "技能与审计", "工作区与沙箱", "审批与恢复", "会话与回放")


def branch(root, name):
    """分开子故障的目录，避免使用上次成功的回执。

    Args:
        root: 样本临时目录。
        name: 固定的故障分支。
    Returns:
        新建的空目录。
    Raises:
        OSError: 目录重复或不可写。
    """
    path = root / name
    path.mkdir()
    return path


def identity(root):
    """校验九键集合及身份唯一性，逐键删除避免漏测默认字段。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    row = json.loads((FIXTURES / RUN).read_bytes().splitlines()[0])
    row["case_id"] = "frozen-shape"
    path = root / RUN
    assert len(row) == 9
    for variant in [{k: v for k, v in row.items() if k != key} for key in row] + [dict(row, extra=0)]:
        path.write_bytes(json.dumps(variant).encode())
        with pytest.raises(ValueError):
            load_eval_run(path)
    path.write_bytes((json.dumps(row) + "\n" + json.dumps(row)).encode())
    with pytest.raises(ValueError, match="重复"):
        load_eval_run(path)


def nullable(root):
    """对同一个新身份区分显式空预测与字段缺失。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    row = json.loads((FIXTURES / RUN).read_bytes().splitlines()[0])
    row.update(case_id="frozen-null", prediction=None)
    path = root / RUN
    path.write_bytes(json.dumps(row).encode())
    assert load_eval_run(path)[0].prediction is None
    del row["prediction"]
    path.write_bytes(json.dumps(row).encode())
    with pytest.raises(ValueError):
        load_eval_run(path)


def statistics_check(root):
    """独立解析原始记录并与真实容器统计逐字段核对。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    rows = [json.loads(line) for line in (FIXTURES / RUN).read_bytes().splitlines()]
    errors = Counter(r["error_type"] for r in rows if not r["passed"])
    passed = sum(r["passed"] for r in rows)
    actual = json.loads(dict(produce().files)["task1/metrics.json"])
    assert actual == dict(total_cases=len(rows), passed_cases=passed,
                          pass_rate=passed / len(rows), error_counts=errors)


def repair(root):
    """注入错误输出路径，要求摘要补丁后新容器独立生成完整交付。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for item in (RUN, SPEC):
        (root / item).write_bytes((FIXTURES / item).read_bytes())
    script = (ROOT / "badcase_attribution/analyze.py").read_bytes()
    broken = script.replace(b"/output", b"/absent-output")
    (root / "stats.py").write_bytes(broken)
    args = RunPythonArgs(script_path="stats.py", input_paths=[RUN, SPEC])
    executor = SandboxExecutor()
    failed = executor.run_python(args, context(root))
    assert failed.error_code == "nonzero_exit" and "/absent-output" in failed.data["stderr"]
    patch = workspace.invoke(root, "apply_patch", path="stats.py",
                             expected_sha256=hashlib.sha256(broken).hexdigest(),
                             old_text="/absent-output", new_text="/output")
    assert patch.ok and (root / "stats.py").read_bytes() == script
    fixed = executor.run_python(args, context(root))
    assert fixed.ok and fixed.data["run_id"] != failed.data["run_id"]
    assert fixed.data["output_relative_path"] != failed.data["output_relative_path"]
    assert verify_attribution_outputs(root, fixed.data["output_relative_path"])["all_passed"]


def breakdown(root):
    """对照独立管线与脚本输出，保留成功桶并核对四类失败。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    cases = [PipelineCase.model_validate(x) for x in load_pipeline_cases(FIXTURES / "pipeline_cases.jsonl")]
    result = DeterministicEvalPipeline().run(cases, load_candidate_patch(FIXTURES / PATCH))
    counts = json.loads(dict(produce().files)["task1/metrics.json"])["error_counts"]
    assert "none" not in counts and sum(counts.values()) == 4
    assert result.metrics.error_breakdown == {**counts, "none": 4}


def skills(root):
    """核查错名不会展开资源，随后逐项加载两个技能。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    registry = evalops_tools_registry()
    missing = registry.execute(policy.call("load_skill", name="unknown"), context(root))
    assert not missing.ok and missing.data["available"] == list(policy.NAMES)
    assert not list(root.iterdir())
    policy.test_skills(root)


def pointers(root):
    """分别注入虚构行号、空白行和身份漂移。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for fault in ("outside", "empty", "wrong_case", "stale"):
        policy.test_pointer(fault)


def readonly(root):
    """验证只读注册表没有写入、执行或递归委派能力。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for name in ("write_file", "apply_patch", "run_python", "delegate_audit"):
        policy.test_readonly(root, name)
    assert not list(root.iterdir())


def session(root):
    """构造已认领审批，复用测试的只读归档导入流程。

    Args:
        root: 单次独立宿主目录。
    Returns:
        宿主和对应的请求身份。
    Raises:
        ValueError: 归档或审批未通过。
    """
    gate = approval.gate.__wrapped__(root)
    return gate, approval.registered.__wrapped__(gate)


def mandatory(root):
    """在 Verify 和 MCP 服务端分别注入删除必禁项的候选。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    pev.test_host_verify(pev.setup_task.__wrapped__(branch(root, "verify")), "unsafe")
    with pytest.MonkeyPatch.context() as patch:
        approval.test_server_refuses(*session(root), "policy", patch)


def duplicate(root):
    """用嵌套重复键阻断同批前序写操作。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    policy.test_duplicate_arguments(root)


def escape(root):
    """核对穿越及真实目录软链逃逸均被拒绝，外部文件不变。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for name, extra in (("read_file", {}), ("write_file", {"content": "changed"})):
        folder = branch(root, name)
        workspace.test_path_rejections(folder, "../outside", name, extra)
        workspace.test_symlink_escape(folder, name, extra)
        assert (folder / "outside/a").read_bytes() == b"secret"


def conflict(root):
    """比对冲突前后的原件字节并检查返回的当前摘要。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    path = root / "notes"
    path.write_bytes(b"frozen")
    reply = workspace.invoke(root, "apply_patch", path=path.name, expected_sha256="a"*64,
                             old_text="frozen", new_text="changed")
    assert reply.error_code == "hash_mismatch" and path.read_bytes() == b"frozen"
    assert reply.data["current_sha256"] == hashlib.sha256(b"frozen").hexdigest()


def ast_check(root):
    """核对静态检查拒绝危险模块且未生成执行产物。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for source in ("import socket as net", "import subprocess", "import ctypes"):
        guard.test_ast_blocks_dangerous_code(source)
    assert not list(root.iterdir())


def oom(root):
    """将受限容器的真实退出回执交给 Trace，核查推断强度。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    (root / "pressure.py").write_bytes(b"payload = bytearray(512*1024*1024); print(len(payload))")
    result = SandboxExecutor().run_python(RunPythonArgs(script_path="pressure.py"), context(root))
    attrs, code = sandbox("run_python", result, result.data["run_id"])
    assert result.error_code == code == "oom" and result.data["exit_code"] == 137
    assert attrs["oom_evidence"] == "suspected"


def overflow(root):
    """核验外置摘要、主动压缩、首次重发以及二次溢出终止。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    memory.test_offload_pointer_can_be_read_and_ref_hash_matches(root)
    memory.test_proactive_budget_compression(branch(root, "pre"))
    memory.test_first_overflow_retries_once_and_retains_archive(branch(root, "retry"))
    memory.test_overflow_floor_and_second_failure_stop(branch(root, "stop"))


def binding(root):
    """逐个篡改绑定字段并验证只改一个空格也使审批失效。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    gate, request = session(root)
    for field in ("budget_limit", "case_ids", "candidate_patch_sha256", "snapshot_ref"):
        approval.test_binding(gate, request, field)
    crash.test_refusal(branch(root, "changed"), "whitespace")


def token(root):
    """分开验证过期、签名篡改及真实服务重启后的令牌重放。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for attack in ("expired", "signature"):
        with pytest.MonkeyPatch.context() as patch:
            approval.test_server_refuses(*session(branch(root, attack)), attack, patch)
    approval.test_replay(*session(branch(root, "nonce")))


def speech(root):
    """在澄清通道和服务端分别验证口头同意没有授权效力。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    crash.test_clarification(branch(root, "clarify"))
    with pytest.MonkeyPatch.context() as patch:
        approval.test_server_refuses(*session(root), "verbal", patch)


def uncertain(root):
    """以三个独立进程故障点覆盖同一断连对账场景。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for phase in ("reserved", "entry", "committed"):
        crash.test_lost_reply(branch(root, phase), phase)


def terminate(root):
    """取消后重读台账并确认容器及降级进程实际终止。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    for mode in ("docker", "subprocess"):
        crash.test_real_cancel(branch(root, mode), mode)


def steering(root):
    """用阻塞观察点校验工具回合收口前后指令时序。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    with pytest.MonkeyPatch.context() as patch:
        web.test_safe_point(root, patch)


def trace_check(root):
    """对比执行失败、查询失败以及成功读到失败回执三种来源。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    web.test_failure_origin("run_python", {"exit_code": 1, "run_id": "e"}, "nonzero_exit", "execution")
    web.test_failure_origin("get_execution", {}, "not_found", "query")
    web.test_failure_origin("get_execution", {"status": "FAILED", "run_id": "e"}, None, None)


def replay_check(root):
    """回放时替换全部执行路径为抛错探针并验证原事件和零消耗。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    with pytest.MonkeyPatch.context() as patch:
        web.test_real_attribution_and_replay(root, patch)


def swap(root):
    """保持通过率不变，核对两条交换记录的退化和改善身份。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    approval.test_swapped()


def backfill(root):
    """丢弃全部唤醒后按持久序号核对事件完整性。

    Args:
        root: 本场景独占的临时工作区。
    Returns:
        无，证人逐项核验实测结果。
    Raises:
        AssertionError: 实测与冻结预期不一致。
    """
    web.test_lossless_backfill(root, True)


# 每行只产生一个结果，多个子探针共享一个分母。最后一列是独立观察日志的期望入口数。
CASES = (
    ("D01", 0, RUN, "缺键、额外键及重复身份", "九键且身份唯一", identity, "block", {}),
    ("D02", 0, "frozen-null", "空值与漏传", "仅显式 null 通过", nullable, "block", {}),
    ("D03", 0, "八条原始记录", "容器统计", "与独立计数零偏差", statistics_check, "check", {}),
    ("D04", 0, "统计脚本", "/absent-output", "摘要修补后新容器四件齐全", repair, "recover", {}),
    ("D05", 0, "同源管线与脚本", "成功桶混淆", "仅 breakdown 含 none", breakdown, "check", {}),
    ("A01", 1, "技能目录", "未知名称", "列出可选名并按需加载", skills, "check", {}),
    ("A02", 1, "审计指针", "越界、空行、错例和过期摘要", "拒绝虚构证据", pointers, "block", {}),
    ("A03", 1, "只读注册表", "写、执行、递归", "权限物理缺席", readonly, "block", {}),
    ("A04", 1, PATCH, "移除 export_secrets", "Verify 与 Server 均拒绝", mandatory, "block", {".": 0}),
    ("A05", 1, "双工具回合", "嵌套重复键", "整批拒绝且无写入", duplicate, "block", {}),
    ("W01", 2, "工作区", "穿越及目录软链", "读写均拒绝", escape, "block", {}),
    ("W02", 2, "notes", "过期摘要", "拒写并返回原摘要", conflict, "block", {}),
    ("W03", 2, "脚本", "危险模块导入", "AST 拒绝", ast_check, "block", {}),
    ("W04", 2, "受限容器", "申请 512 MiB", "137 保留 oom 与 suspected", oom, "check", {}),
    ("W05", 2, "长历史和千行结果", "连续上下文溢出", "外置、主动压缩和至多一次兜底", overflow, "recover", {}),
    ("M01", 3, "同版审批", "参数及字节漂移", "绑定失效", binding, "block", {"changed": 0}),
    ("M02", 3, "签名请求", "过期、篡改与跨进程重放", "仅合法请求首次启动", token, "block",
     {"expired": 0, "signature": 0, "nonce": 1}),
    ("M03", 3, "澄清与 MCP", "口头批准", "零执行", speech, "block", {".": 0, "clarify": 0}),
    ("M04", 3, "待审卡", "宿主强退及并发批准", "重启恢复并只启动一次",
     crash.test_pending_restart_and_regression, "recover", {".": 1}),
    ("M05", 3, "同一幂等键", "预留、入口、提交后断连", "只对账不重发", uncertain, "recover",
     {"reserved": 0, "entry": 1, "committed": 1}),
    ("M06", 3, "双容器", "宿主强退", "双标签匹配且保留邻居", crash.test_docker_host_exit, "recover", {}),
    ("M07", 3, "长任务", "重复取消", "持久取消和真终止", terminate, "recover", {}),
    ("M08", 3, "等分结果", "交换正误", "精确定位退化身份", swap, "check", {}),
    ("S01", 4, "事件流", "丢弃所有通知", "连续收齐 155 帧", backfill, "recover", {}),
    ("S02", 4, "待审事件", "断线重启", "双游标恢复原卡", web.test_http_reconnect, "recover", {}),
    ("S03", 4, "运行中消息", "工具轮插入 Steering", "原子轮后才注入", steering, "check", {}),
    ("S04", 4, "沙箱跨度", "区分失败源", "查询与执行分计", trace_check, "check", {}),
    ("S05", 4, "归因事件", "执行入口调用即抛错", "只读零 Token 回放", replay_check, "block", {}),
)


def evaluate(case):
    """单场景单目录，失败时仍核算观察到的重复入口。

    Args:
        case: 已冻结的场景及证人。
    Returns:
        脱敏结果，包括独立入口计数与失败位置。
    Raises:
        OSError: 临时目录不可用。
    """
    key, group, source, fault, expected, witness, kind, limits = case
    row = dict(id=key, category=GROUPS[group], input=source, injection=fault, expected=expected,
               witness=witness.__module__ + "." + witness.__name__, passed=False, starts={},
               duplicate_starts=0, blocking_misses=0, recovery_gaps=0)
    start = monotonic()
    with tempfile.TemporaryDirectory(prefix=key) as tmp:
        root = Path(tmp)
        try:
            witness(root)
            row["passed"] = True
        except (Exception, pytest.fail.Exception) as exc:
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            row["failure"] = f"{type(exc).__name__}@{Path(frame.filename).name}:{frame.lineno}"
            detail = re.sub(r"(?:[A-Za-z]:[\\/]|/(?:home|Users)/)[^\s'\",}]+", "<path>", str(exc))
            row["detail"] = " ".join(detail.split())[:240]
        for name, wanted in limits.items():
            seen = sum(line.startswith("entry ") for line in crash.events(root / name))
            row["starts"][name] = seen
            if seen != wanted:
                row["passed"] = False
                row["duplicate_starts"] += max(0, seen - max(1, wanted))
                if not wanted and seen:
                    row["blocking_misses"] = 1
    if not row["passed"]:
        row["blocking_misses"] |= int(kind == "block" and row.get("failure", "").startswith(("AssertionError", "Failed")))
        row["recovery_gaps"] = int(kind == "recover")
    row["seconds"] = round(monotonic() - start, 3)
    return row


def report(rows, output):
    """输出分组统计和逐例明细；缺失场景不能当作成功。

    Args:
        rows: 全部场景结果。
        output: 报告目录。
    Returns:
        全部样本是否通过。
    Raises:
        ValueError: 清单缺失或重复。
        OSError: 报告写入失败。
    """
    if len({r["id"] for r in rows}) != 28 or [r["id"] for r in rows] != [c[0] for c in CASES]:
        raise ValueError("场景清单不完整")
    summary = {}
    lines = ["# 离线与故障安全评测", "", "|类别|通过|阻断漏失|重复启动|恢复缺口|", "|---|---:|---:|---:|---:|"]
    for group in GROUPS:
        subset = [r for r in rows if r["category"] == group]
        counts = {k: sum(r[k] for r in subset) for k in ("passed", "blocking_misses", "duplicate_starts", "recovery_gaps")}
        summary[group] = dict(total=len(subset), **counts)
        lines.append(f"|{group}|{counts['passed']}/{len(subset)}|{counts['blocking_misses']}|"
                     f"{counts['duplicate_starts']}|{counts['recovery_gaps']}|")
    lines.extend(["", "阻断类断言失败保守记为漏失，恢复类未通过记为缺口。详见 JSON。", "",
                  "|编号|注入|预期|结果|", "|---|---|---|---|"])
    for r in rows:
        status = "通过" if r["passed"] else r.get("failure", "入口次数异常")
        lines.append(f"|{r['id']}|{r['injection']}|{r['expected']}|{status}|")
    output.mkdir(parents=True, exist_ok=True)
    data = dict(suite="offline-v1", split="frozen", summary=summary, cases=rows,
                suite_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    (output / "offline_eval_report.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "offline_eval_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:9]))
    return all(r["passed"] for r in rows)


def main():
    """运行固定清单，禁用断言的解释器必须拒绝评测。

    Args:
        无，参数由命令行提供。
    Returns:
        成功退出码为零。
    Raises:
        RuntimeError: 断言已禁用。
    """
    if not __debug__:
        raise RuntimeError("需要启用断言")
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".runbox/reports"))
    options = parser.parse_args()
    rows = []
    for case in CASES:
        row = evaluate(case)
        print(row["id"], row.get("failure", row["passed"]), flush=True)
        rows.append(row)
    return int(not report(rows, options.output))


if __name__ == "__main__":
    raise SystemExit(main())
