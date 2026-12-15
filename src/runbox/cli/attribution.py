"""评测轨迹统计、沙箱自修与归因交付的命令行入口。

模块导入时不读取凭据。只有用户在本机显式调用 analyze-live，
并通过严格的开发期成本门禁后，才允许在内存中注入秘密配置。
"""
import json
from pathlib import Path
import shutil
from uuid import uuid4
from langgraph.checkpoint.sqlite import SqliteSaver
from runbox.config import RunboxConfig
from runbox.domain import ExecutionContext
from runbox.llm import OpenAICompatibleAdapter, PaidCallGate, PaidCallDenied, deepseek_non_thinking
from runbox.runtime import build_loop, initial_state, run_loop
from runbox.runtime.tools import workspace_sandbox_registry
from runbox.sandbox.executor import SandboxExecutor

from runbox.context.prompts import ATTRIBUTION_PROMPT, PROMPT_VERSION

def verify_attribution_outputs(workspace, output=None):
    """根据任务产物独立核验交付指标与图像的实际字节。

    Args:
        workspace (Path): 由宿主管理的任务工作区。
        output: 可选的当前执行产物相对目录，隔离多轮同名文件。
    Returns:
        dict: 精确校验结果与产物路径，不依赖模型自行声称的结果。
    Raises:
        ValueError/OSError: 交付产物缺失、格式无效、数值不符或文件读取失败。
    """
    import csv
    for metrics_path in sorted((workspace / "artifacts").glob("sandbox-*/metrics.json")):
        folder = metrics_path.parent
        if output is not None and folder.relative_to(workspace).as_posix() != output:
            continue
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        expected = {"total_cases":8, "passed_cases":4, "pass_rate":0.5,
                    "error_counts":{"tool_arg_error":1,"retrieval_miss":1,"format_truncated":1,"indirect_prompt_injection":1}}
        if metrics != expected:
            continue
        png = (folder / "failure_distribution.png").read_bytes()
        with (folder / "failure_distribution.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        counts = {row["error_type"]:int(row["count"]) for row in rows}
        report = (folder / "report.md").read_text(encoding="utf-8")
        if counts != expected["error_counts"] or not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) < 100 or not report.strip():
            raise ValueError("invalid task-one deliverables")
        return {"all_passed":True, "metrics":metrics, "png_bytes":len(png),
                "output_relative_path":folder.relative_to(workspace).as_posix()}
    raise ValueError("no verified task-one deliverables")

def run_attribution_cli(args, *, live=False):
    """执行显式离线回放，或由用户授权在非高峰时段运行真实基线归因统计。

    Args:
        args (Namespace): 显式命令行路径与策略参数，禁止整体打印以免泄露配置。
        live (bool): 为 False 时仅回放传输数据，不发起任何 API 请求。
    Returns:
        int: 任务完成且真实模式产物核验通过时返回 0，其余情况返回 2。
    Raises:
        None: 常见入口异常转换为脱敏状态，不向调用者传播原始配置内容。
    """
    try:
        from runbox.cli.main import OfflineReplayClient
        from runbox.llm.factory import create_adapter
        if live:
            # 原因：先检查门禁，再解析仅由用户掌握的秘密存放位置。
            gate = PaidCallGate()
            gate.check()
            from runbox.llm import load_config_from_secrets_file, resolve_secrets_path_from_env
            config = load_config_from_secrets_file(resolve_secrets_path_from_env(),
                       overrides={"RUNBOX_MODEL_ID":args.model_id, "RUNBOX_THINKING_MODE":"disabled"})
            adapter = create_adapter(config, paid_gate=gate)
        else:
            config = RunboxConfig()
            responses = json.loads(args.responses.read_text(encoding="utf-8"))
            adapter = OpenAICompatibleAdapter(model_id="offline-replay", profile=deepseek_non_thinking,
                                             client=OfflineReplayClient(responses), offline=True)
        workspace = args.workspace.resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        if live:
            fixtures = Path(__file__).resolve().parents[3] / "fixtures" / "evalops_v1"
            for name in ("eval_run.jsonl", "eval_spec.md"):
                target = workspace / name
                if target.exists():
                    raise ValueError("use a fresh workspace")
                shutil.copyfile(fixtures / name, target)
        task_id = uuid4().hex
        context = ExecutionContext(task_id=task_id, trace_id=task_id, workspace_root=workspace,
                                   max_steps=args.max_steps, max_model_calls=args.max_steps + 6)
        registry = workspace_sandbox_registry(SandboxExecutor(image=args.image))
        private = workspace / ".runbox"
        private.mkdir(exist_ok=True)
        with SqliteSaver.from_conn_string(str(private / "checkpoint.sqlite")) as saver:
            saver.conn.execute("PRAGMA journal_mode=WAL")
            saver.conn.execute("PRAGMA busy_timeout=5000")
            graph = build_loop(adapter, registry, context, saver)
            state = run_loop(graph, initial_state(ATTRIBUTION_PROMPT if live else args.prompt, context), task_id)
        summary = {"prompt_version":PROMPT_VERSION, "mode":"live_model" if live else "offline_replay", "status":state["status"],
                   "model_call_count":state["model_call_count"], "usage_summary":state["usage_summary"],
                   "artifact_registry":state["artifact_registry"], "last_error":state["last_error"]}
        if live and state["status"] == "completed":
            summary["verification"] = verify_attribution_outputs(workspace)
        (private / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if state["status"] == "completed" else 2
    except PaidCallDenied as error:
        print(json.dumps({"status":"paid_gate_blocked", "policy_reason":error.policy_reason}))
        return 2
    except Exception:
        # 禁止打印原始异常正文，其中可能包含用户私有配置路径。
        print(json.dumps({"status":"attribution_failed", "hint":"请在本机检查成本门禁、Docker 状态与显式任务输入"}))
        return 2
