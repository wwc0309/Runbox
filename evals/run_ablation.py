"""7C 真实非高峰 2×2 消融评测受控启动脚本。

仅在显式传入 --authorized 且通过 PaidCallGate 非高峰门禁后，从外部私有路径内存注入配置；
严禁打印任何密钥、配置路径或模型推理原文。支持按 --limit 分批试算与断点续跑。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import openai

from evals.ablation_runner import Controls, run_matrix
from evals.suites.ablation_v1 import DEV_TASKS, TASKS, approve, judge
from runbox.llm import load_config_from_secrets_file, resolve_secrets_path_from_env


def build_controls(model_id: str, max_calls: int, max_tokens: int) -> Controls:
    """构造四臂共享的冻结控制变量配置。

    Args:
        model_id: 经 /v1/models 核验的模型标识。
        max_calls: 单格含子审计与重试的最大请求上限。
        max_tokens: 单次最大输出 Token 上限。
    Returns:
        Controls: 四臂共享控制配置。
    Raises:
        ValueError: 参数越界。
    """
    return Controls(
        model_id=model_id,
        version=model_id,
        environment="windows-docker-evalops-v1",
        approval="ablation_v1.approve",
        judge="ablation_v1.judge",
        calls=max_calls,
        max_tokens=max_tokens,
    )


def main(argv: list[str] | None = None) -> int:
    """运行受控 2×2 消融评测并输出脱敏汇总。

    Args:
        argv: 可选显式参数列表。
    Returns:
        int: 全部请求未触发硬拒绝且完成写入返回 0，否则返回 2。
    Raises:
        无: 门禁或授权失败输出脱敏状态码。
    """
    parser = argparse.ArgumentParser(description="Runbox 7C 2x2 ablation runner")
    parser.add_argument("--output", type=Path, default=Path("evidence/stage07"))
    parser.add_argument("--model-id", default="deepseek-flash")
    parser.add_argument("--limit", type=int, default=2)
    parser.add_argument("--max-calls", type=int, default=32)
    parser.add_argument("--max-tokens", type=int, default=8192)
    parser.add_argument("--authorized", action="store_true")
    args = parser.parse_args(argv)

    if not args.authorized:
        print(json.dumps({"status": "unauthorized", "hint": "必须经用户明确授权后传入 --authorized"}, ensure_ascii=False))
        return 2

    cfg = load_config_from_secrets_file(
        resolve_secrets_path_from_env(),
        overrides={"RUNBOX_MODEL_ID": args.model_id},
    )
    if cfg.deepseek_api_key is None:
        print(json.dumps({"status": "missing_key"}, ensure_ascii=False))
        return 2
    api_key = cfg.deepseek_api_key.get_secret_value()
    base_url = cfg.deepseek_base_url

    def factory():
        """按当前事件循环创建独立异步客户端，不在外层打印或持久化密钥。

        Args:
            无。
        Returns:
            AsyncOpenAI: 禁用 SDK 隐式重试的真实客户端实例。
        Raises:
            无。
        """
        return openai.AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=0)

    controls = build_controls(args.model_id, args.max_calls, args.max_tokens)
    report = run_matrix(
        TASKS,
        DEV_TASKS,
        controls,
        args.output,
        factory,
        approve,
        judge,
        limit=args.limit,
        live=True,
        authorized=True,
        rates=None,
    )
    summary = {
        "prompt_version": report["prompt_version"],
        "mode": report["mode"],
        "complete_pairs": report["complete_pairs"],
        "missing_cells": len(report["missing_cells"]),
        "arms": report["arms"],
        "pairs": {k: {pk: pv for pk, pv in v.items() if pk != "differences"} for k, v in report["pairs"].items()},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
