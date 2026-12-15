"""真实 Docker 生产证据、跨容器契约断言和归因修订与独立审计离线闭环。"""

import json

from runbox.cli.audit import run_offline_audit_flow
from runbox.domain import ExecutionContext
from runbox.evalops.evidence import PATCH, REPORT, RUN, SPEC, produce
from runbox.sandbox.executor import RunPythonArgs, SandboxExecutor
from runbox.skills.loader import LoadSkill, load_skill
from runbox.workspace.files import digest


def test_audit_revision_e2e(tmp_path):
    """首版以偏概全，独立审计后必须同时修订报告与配置。

    Args:
        tmp_path: 独立工作区。
    Returns:
        None，断言两轮版本与真实证据相符。
    Raises:
        AssertionError: 闭环缺失。
    """
    result = run_offline_audit_flow(tmp_path, produce())
    assert result["status"] == "completed" and result["paid_api_calls"] == 0
    assert result["model_call_count"] == 12 and result["revisions"] == 1
    first, second = result["receipts"].values()
    assert first["thread_id"] != second["thread_id"]
    failed, passed = first["report"], second["report"]
    assert failed["verdict"] == "fail" and passed["verdict"] == "pass"
    issue, = failed["discrepancies"]
    assert issue["case_id"] == "case_002" and issue["sha256"] == digest((tmp_path / RUN).read_bytes())
    for name in (REPORT, PATCH):
        assert failed["audited_artifacts"][name] != passed["audited_artifacts"][name]
    assert passed["audited_artifacts"] == result["events"][-1]["sha256"]
    assert all(digest((tmp_path / k).read_bytes()) == v for k, v in passed["audited_artifacts"].items())
    assert result["diff"]["changed_cases"] == ["case_004"]
    assert [e["tool"] for e in result["events"] if e["kind"] == "tool"].count("apply_patch") == 3
    assert all(s["status"] == "done" for s in result["plan"]["steps"])


def test_skill_docker(tmp_path):
    """两套脚本在真实容器中验证缺输入、跨容器显式传递和表头漂移。

    Args:
        tmp_path: 独立工作区。
    Returns:
        None，断言成功与预期失败。
    Raises:
        AssertionError: 输入边界或脚本契约失效。
    """
    from runbox.evalops.evidence import FIXTURES

    ctx = ExecutionContext(task_id="skills", trace_id="skills", workspace_root=tmp_path)
    executor = SandboxExecutor()
    for name in (RUN, SPEC, PATCH):
        (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())
    for name in ("badcase_attribution", "regression_gate"):
        load_skill(LoadSkill(name=name), ctx)
    first = executor.run_python(RunPythonArgs(script_path="skills/badcase_attribution/analyze.py",
                                              input_paths=[RUN, SPEC]), ctx)
    assert first.ok
    folder = first.data["output_relative_path"]
    metrics, csv = (folder + "/" + name for name in ("metrics.json", "failure_distribution.csv"))
    assert json.loads((tmp_path / metrics).read_bytes())["passed_cases"] == 4
    assert (tmp_path / csv).read_text(encoding="utf-8").splitlines()[0] == "error_type,count"
    script = "skills/regression_gate/check.py"
    missing = executor.run_python(RunPythonArgs(script_path=script, input_paths=[PATCH]), ctx)
    assert missing.error_code == "nonzero_exit"
    args = RunPythonArgs(script_path=script, input_paths=[PATCH, metrics, csv])
    second = executor.run_python(args, ctx)
    assert second.ok and set(second.data["input_manifest"]) == {PATCH, metrics, csv}
    (tmp_path / csv).write_bytes((tmp_path / csv).read_bytes().replace(b"count", b"total"))
    assert executor.run_python(args, ctx).error_code == "nonzero_exit"
