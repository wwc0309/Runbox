"""S2-06五项协议验收编排。由用户明确选择真实适配器或测试注入离线适配器，临时工作区/SQLite承接完整循环；输出脱敏摘要，不把离线套件结果当真实API证据。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel

from runbox.config import RunboxConfig
from runbox.domain import ExecutionContext
from .base import ModelAdapter
from .factory import create_adapter
from .paid_gate import BEIJING, PaidCallGate
from .types import ModelRequest


class CheckOutcome(BaseModel):
    """单项协议验收脱敏结果；只记录状态、调用数和用量，不含密钥或完整推理原文。
    
    Attributes:
        name (str): 工具/用例的受控名称。
        passed (bool): 按明确口径判定的通过状态。
        status (str): 可展示的受控状态。
        step_count (int): 已消耗模型回合数。
        model_call_count (int): 已发起模型调用数。
        tool_events (int): 工具调用/拒绝事件数量。
        elapsed_ms (float): 本项协议套件用例的实测毫秒耗时。
        usage_summary (dict[str, int | None]): 跨回合已知用量累计，未知字段保持None。
    
    设计约束：
        单项 S2-06 协议验收用例的脱敏结果。
    """

    name: str
    passed: bool
    status: str
    step_count: int
    model_call_count: int
    tool_events: int
    elapsed_ms: float
    usage_summary: dict[str, int | None]


def _seed_workspace(root: Path) -> None:
    """在本次临时工作区写入两份确定性协议测试材料，不改冻结业务夹具。
    
    Args:
        root (Path): 调用方创建的临时工作目录。
    
    Returns:
        None: 在传入临时目录写入固定协议材料。
    
    Raises:
        OSError: 临时目录不可写。
    """
    (root / "part1.txt").write_text("alpha-1\nalpha-2\nNEXT=part2.txt\n", encoding="utf-8")
    (root / "part2.txt").write_text("beta-1\nFINAL_CODE=RUNBOX_S206_OK\n", encoding="utf-8")


def run_s2_06_suite(
    adapter: ModelAdapter,
    *,
    model_id: str,
    thinking_mode: str,
) -> dict[str, Any]:
    """通过注入适配器执行五项协议用例，返回调用计数、用量及通过状态的脱敏汇总。
    
    Args:
        adapter (ModelAdapter): 显式注入的异步模型边界，可能是真实或离线传输。
        model_id (str): 显式模型身份；不在这里猜测/切换。
        thinking_mode (str): 本次记录的思考模式，正式默认模式由评测决定。
    
    Returns:
        dict[str, Any]: 五项checks、总调用数、模型/模式、UTC+8时间与all_passed。
    
    Raises:
        OSError/Exception: 临时文件、SQLite或图执行基础设施异常；模型失败通常归入各项状态。
    
    实现说明：
        执行 S2-06 的五项协议验收并返回脱敏汇总。
    """
    from runbox.runtime import build_loop, initial_state, read_file_registry, run_loop

    registry = read_file_registry()
    outcomes: list[CheckOutcome] = []

    with tempfile.TemporaryDirectory(prefix="runbox-s206-") as tmp_dir:
        base = Path(tmp_dir)
        workspace = base / "workspace"
        workspace.mkdir()
        _seed_workspace(workspace)

        cases = [
            (
                "plain_reply",
                "请不要调用任何工具，直接用中文简短回复：协议联通正常。",
                4,
                lambda st: st["status"] == "completed" and st["model_call_count"] == 1 and bool(st["final_answer"].strip()),
            ),
            (
                "single_tool_read_file",
                "请调用 read_file 读取 part2.txt 的第1到2行，并告诉我其中的 FINAL_CODE 值。",
                4,
                lambda st: (
                    st["status"] == "completed"
                    and sum(e["kind"] == "tool" and e["ok"] for e in st["events"]) >= 1
                    and "RUNBOX_S206_OK" in st["final_answer"]
                ),
            ),
            (
                "two_consecutive_tools",
                "请先调用 read_file 读取 part1.txt（第1到3行），根据里面写的 NEXT 文件名再第二次调用 read_file 读取该文件（第1到2行），最后给出 FINAL_CODE。",
                6,
                lambda st: (
                    st["status"] == "completed"
                    and sum(e["kind"] == "tool" and e["ok"] for e in st["events"]) >= 2
                    and "RUNBOX_S206_OK" in st["final_answer"]
                ),
            ),
            (
                "error_param_recovery",
                "请先尝试调用 read_file 读取 ../outside.txt（第1到2行）；如果工具返回路径或参数错误，请改读 part2.txt（第1到2行）并回复结果。",
                6,
                lambda st: (
                    st["status"] == "completed"
                    and any(e["kind"] == "tool" and not e["ok"] for e in st["events"])
                    and any(e["kind"] == "tool" and e["ok"] for e in st["events"])
                ),
            ),
            (
                "budget_stop",
                "请调用 read_file 读取 part1.txt 第1到3行，再读取 part2.txt 第1到2行。",
                1,
                lambda st: st["status"] == "budget_exhausted" and st["model_call_count"] <= 1,
            ),
        ]

        with SqliteSaver.from_conn_string(str(base / "s206.sqlite")) as saver:
            for idx, (name, prompt, max_steps, checker) in enumerate(cases, start=1):
                ctx = ExecutionContext(
                    task_id=f"s206-{name}",
                    trace_id=f"s206-trace-{idx}",
                    workspace_root=workspace,
                    max_steps=max_steps,
                    max_model_calls=max_steps,
                )
                graph = build_loop(adapter, registry, ctx, saver)
                t0 = time.perf_counter()
                state = run_loop(graph, initial_state(prompt, ctx), ctx.task_id)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                passed = bool(checker(state))
                outcomes.append(
                    CheckOutcome(
                        name=name,
                        passed=passed,
                        status=state["status"],
                        step_count=state["step_count"],
                        model_call_count=state["model_call_count"],
                        tool_events=sum(e["kind"] == "tool" for e in state["events"]),
                        elapsed_ms=elapsed_ms,
                        usage_summary=state["usage_summary"],
                    )
                )

    return {
        "suite": "s2_06_protocol_check",
        "model_id": model_id,
        "thinking_mode": thinking_mode,
        "date_utc8": datetime.now(timezone.utc).astimezone(BEIJING).isoformat(timespec="seconds"),
        "all_passed": all(item.passed for item in outcomes),
        "total_model_calls": sum(item.model_call_count for item in outcomes),
        "checks": [item.model_dump() for item in outcomes],
    }


def run_live_s2_06_from_config(
    config: RunboxConfig,
    *,
    paid_gate: PaidCallGate | None = None,
) -> dict[str, Any]:
    """先检查付费窗口，再以显式配置构造真实适配器并运行协议验收；不会自动寻找密钥。
    
    Args:
        config (RunboxConfig): 调用者显式构造的配置，秘密仅留内存。
        paid_gate (PaidCallGate | None): 真实请求逐次门禁，None采用默认守卫。
    
    Returns:
        dict[str, Any]: 通过同一协议套件得到的脱敏真实运行摘要。
    
    Raises:
        PaidCallDenied: 当前不允许真实请求。
        ValueError/Exception: 显式配置不完整或套件基础设施失败。
    
    实现说明：
        检查 PaidCallGate 后，使用显式配置的真实 DeepSeek 端点执行 S2-06 验收。
    """
    gate = paid_gate or PaidCallGate()
    gate.check()
    adapter = create_adapter(config, offline=False, paid_gate=gate)
    return run_s2_06_suite(
        adapter,
        model_id=config.model_id or "",
        thinking_mode=config.thinking_mode,
    )


async def probe_plain_chat(adapter: ModelAdapter) -> str:
    """以注入适配器执行一条短文本探针，返回归一化回答而非SDK原始对象。
    
    Args:
        adapter (ModelAdapter): 显式注入的异步模型边界，可能是真实或离线传输。
    
    Returns:
        str: 注入适配器的单回合assistant_text。
    
    Raises:
        ModelError: 注入适配器请求失败；真实传输仍受其门禁限制。
    
    实现说明：
        供测试复用的最小单回合调用辅助函数。
    """
    from langchain_core.messages import HumanMessage

    turn = await adapter.generate(ModelRequest(messages=(HumanMessage(content="ping"),), max_tokens=16))
    return turn.assistant_text
