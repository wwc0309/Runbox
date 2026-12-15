"""参数化CLI分派层。run使用显式离线响应，live-check仅在用户本机授权且通过时段门禁后读取参数化秘密；只输出脱敏摘要，不隐式从配置模型加载密钥。"""
import argparse
import sys
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from langgraph.checkpoint.sqlite import SqliteSaver
from runbox.domain import ExecutionContext
from runbox.llm import (
    ModelError,
    OpenAICompatibleAdapter,
    PaidCallDenied,
    PaidCallGate,
    SecretLoadError,
    deepseek_non_thinking,
    load_config_from_secrets_file,
    resolve_secrets_path_from_env,
    run_live_s2_06_from_config,
)
from runbox.runtime import build_loop, initial_state, read_file_registry, run_loop


class OfflineReplayClient:
    """显式离线响应传输替身；真实编排/协议/工具仍照常执行，输出不得算真实API证据。
    
    Attributes:
        _responses (Iterator): 调用者显式提供的离线响应迭代器，不包含网络请求结果。
        chat (SimpleNamespace): 模拟 SDK 调用结构的离线分派入口。

    设计约束：
        仅传输层使用替身；响应必须来自调用者显式提供的 JSON 数据。
    """

    def __init__(self, responses):
        """绑定调用者给出的离线响应迭代器与SDK形状接口。
        
        Args:
            responses (Iterable[Any]): 显式离线响应序列，不从网络获得。
        
        Returns:
            None: 仅初始化内部状态，不触发模型或业务动作。
        
        Raises:
            None: 不主动抛出业务异常；调用方须满足本函数输入契约。
        """
        self._responses = iter(responses)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        """按顺序返回显式离线响应；仅传输层回放，不伪装成真实模型推理。
        
        Args:
            kwargs (dict[str, Any]): 匹配SDK调用形状的请求键值，离线回放不使用真实凭据。
        
        Returns:
            Any: 调用方提供的下一个离线响应对象，不是实时模型输出。
        
        Raises:
            ValueError: 显式离线响应已经耗尽。
        """
        try:
            return next(self._responses)
        except StopIteration:
            raise ValueError("offline responses exhausted") from None


def _run_offline_replay(args) -> int:
    """用显式回放数据驱动真实适配器、只读工具和临时SQLite图，输出运行摘要。
    
    Args:
        args (argparse.Namespace): 对应子命令解析后的显式参数。
    
    Returns:
        int: completed时为0，非完成或输入错误时为2；stdout输出结构化摘要。
    
    Raises:
        Exception: 现有OSError/ValueError以外的基础设施异常可能传播。
    """
    try:
        responses = json.loads(args.responses.read_text(encoding="utf-8"))
        if not isinstance(responses, list):
            raise ValueError("response array required")
        context = ExecutionContext(
            task_id="offline-cli",
            trace_id="offline-cli",
            workspace_root=args.workspace.resolve(),
            max_steps=args.max_steps,
            max_model_calls=args.max_steps,
        )
        adapter = OpenAICompatibleAdapter(
            model_id="offline-replay",
            profile=deepseek_non_thinking,
            client=OfflineReplayClient(responses),
            offline=True,
        )
        with tempfile.TemporaryDirectory(prefix="runbox-loop-") as scratch:
            with SqliteSaver.from_conn_string(str(Path(scratch) / "loop.sqlite")) as saver:
                graph = build_loop(adapter, read_file_registry(), context, saver)
                state = run_loop(graph, initial_state(args.prompt, context), context.task_id)
        print(
            json.dumps(
                {
                    "mode": "offline_replay",
                    "status": state["status"],
                    "step_count": state["step_count"],
                    "final_answer": state["final_answer"],
                    "tool_events": sum(e["kind"] == "tool" for e in state["events"]),
                    "last_error": state["last_error"],
                },
                ensure_ascii=False,
            )
        )
        return 0 if state["status"] == "completed" else 2
    except (OSError, ValueError):
        print(json.dumps({"status": "invalid_input", "message": "Invalid explicit CLI input"}))
        return 2


def _run_live_check(args, *, paid_gate: PaidCallGate | None = None) -> int:
    """先过时段门禁再解析用户传入的密钥位置；执行本机授权验收并仅输出脱敏摘要。
    
    Args:
        args (argparse.Namespace): 对应子命令解析后的显式参数。
        paid_gate (PaidCallGate | None): 真实请求逐次门禁，None采用默认守卫。
    
    Returns:
        int: 五项全部通过为0，否则为2；仅输出受控摘要或脱敏失败。
    
    Raises:
        Exception: 已列出的策略/输入/模型失败转换为退出码；其他基础设施异常可能传播。
    """
    gate = paid_gate or PaidCallGate()
    try:
        gate.check()
        secrets_path = args.secrets_file or resolve_secrets_path_from_env()
        overrides = {}
        if args.model_id:
            overrides["RUNBOX_MODEL_ID"] = args.model_id
        if args.thinking_mode:
            overrides["RUNBOX_THINKING_MODE"] = args.thinking_mode
        if args.base_url:
            overrides["DEEPSEEK_BASE_URL"] = args.base_url
        config = load_config_from_secrets_file(secrets_path, overrides=overrides)
        summary = run_live_s2_06_from_config(config, paid_gate=gate)
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if summary.get("all_passed") else 2
    except PaidCallDenied as error:
        print(json.dumps({"status": "paid_gate_blocked", "policy_reason": error.policy_reason}))
        return 2
    except (SecretLoadError, ValueError) as error:
        print(json.dumps({"status": "invalid_input", "message": str(error)}))
        return 2
    except ModelError as error:
        print(json.dumps({"status": "model_error", **error.as_dict()}))
        return 2


def main(argv=None):
    """解析run/live-check子命令并分派入口；返回进程退出码，不自动执行未请求的路径。
    
    Args:
        argv (Sequence[str] | None): 显式参数列表；None交由argparse读取进程命令行。
    
    Returns:
        int: 被选子命令的退出码（成功0、业务/输入失败2）；调用者负责SystemExit。
    
    Raises:
        SystemExit: argparse帮助/参数错误；其他异常遵循被分派入口的处理边界。
    """
    parser = argparse.ArgumentParser(description="Runbox minimal CLI")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument(
        "--responses",
        type=Path,
        required=True,
        help="Explicit offline Chat Completions response array; no network",
    )
    run.add_argument("--prompt", required=True)
    run.add_argument("--max-steps", type=int, default=8)

    live = commands.add_parser("live-check", help="Run S2-06 protocol suite during off-peak hours")
    live.add_argument(
        "--secrets-file",
        type=Path,
        default=None,
        help="External .txt/.env path outside repo (defaults to RUNBOX_SECRETS_FILE)",
    )
    live.add_argument("--model-id", default=None, help="Explicit verified DeepSeek model_id")
    live.add_argument("--thinking-mode", choices=("disabled", "enabled"), default=None)
    live.add_argument("--base-url", default=None)

    analyze = commands.add_parser("analyze", help="Seven-tool offline replay; zero API requests")
    analyze.add_argument("--workspace", type=Path, required=True)
    analyze.add_argument("--responses", type=Path, required=True)
    analyze.add_argument("--prompt", required=True)
    analyze.add_argument("--max-steps", type=int, default=30)
    analyze.add_argument("--image", default="runbox-sandbox:py311")
    analyze_live = commands.add_parser("analyze-live", help="User-only off-peak task-one verification")
    analyze_live.add_argument("--workspace", type=Path, required=True)
    analyze_live.add_argument("--max-steps", type=int, default=30)
    analyze_live.add_argument("--model-id", default="deepseek-flash")
    analyze_live.add_argument("--image", default="runbox-sandbox:py311")
    audit = commands.add_parser("audit", help="离线归因下钻、独立审计与候选补丁修订流程（使用真实受限 Docker）")
    audit.add_argument("--workspace", type=Path, required=True)
    for name in ("regression", "serve", "replay"):
        commands.add_parser(name, add_help=False)
    # 复用独立模块的参数校验，防止两份解析器演化出不同契约。
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["regression"]:
        from runbox.cli.regression import regression_main
        regression_main(argv[1:])
        return 0
    if argv and argv[0] in ("serve", "replay"):
        from runbox.cli.console import console_main
        console_main(argv)
        return 0
    args = parser.parse_args(argv)
    if args.command == "audit":
        from runbox.cli.audit import run_audit_cli
        return run_audit_cli(args)
    if args.command in ("analyze", "analyze-live"):
        from runbox.cli.attribution import run_attribution_cli
        return run_attribution_cli(args, live=args.command == "analyze-live")
    if args.command == "run":
        return _run_offline_replay(args)
    if args.command == "live-check":
        return _run_live_check(args)
    return 2
