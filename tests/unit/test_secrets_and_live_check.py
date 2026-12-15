"""外部秘密参数化加载与 S2-06 验收器的离线测试，仅使用构造数据。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from runbox.cli import main as cli_main
from runbox.config import RunboxConfig
from runbox.llm import (
    ModelAdapter,
    ModelRequest,
    ModelTurn,
    OpenAICompatibleAdapter,
    PaidCallGate,
    ProviderState,
    SecretLoadError,
    StopReason,
    ToolCall,
    Usage,
    deepseek_non_thinking,
    load_config_from_secrets_file,
    resolve_secrets_file,
    resolve_secrets_path_from_env,
    run_s2_06_suite,
)
from runbox.llm.paid_gate import BEIJING


def test_load_txt_secrets_file_with_bom_and_preserve_config_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_file = tmp_path / "key.txt"
    secret_file.write_bytes(
        "\ufeff# local comment\nDEEPSEEK_API_KEY='synthetic-secret-token-xyz'\nUNKNOWN_KEY=ignored\n".encode(
            "utf-8"
        )
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ambient-ignored-secret")
    assert RunboxConfig().deepseek_api_key is None

    cfg = load_config_from_secrets_file(
        secret_file, overrides={"RUNBOX_MODEL_ID": "verified-model-id"}
    )
    assert cfg.deepseek_api_key is not None
    assert cfg.deepseek_api_key.get_secret_value() == "synthetic-secret-token-xyz"
    assert cfg.model_id == "verified-model-id"
    assert "synthetic-secret-token-xyz" not in repr(cfg)
    assert "deepseek_api_key" not in cfg.model_dump()


def test_resolve_secrets_directory_single_and_ambiguous(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(SecretLoadError):
        resolve_secrets_file(empty_dir)

    single_dir = tmp_path / "single"
    single_dir.mkdir()
    only = single_dir / "deepseek.txt"
    only.write_text("DEEPSEEK_API_KEY=synthetic-dir-key\n", encoding="utf-8")
    assert resolve_secrets_file(single_dir) == only

    (single_dir / "extra.env").write_text("DEEPSEEK_API_KEY=other\n", encoding="utf-8")
    with pytest.raises(SecretLoadError):
        resolve_secrets_file(single_dir)


def test_malformed_secret_line_redacts_secret_content(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.txt"
    bad_file.write_text("DEEPSEEK_API_KEY synthetic-sensitive-value\n", encoding="utf-8")
    with pytest.raises(SecretLoadError) as exc_info:
        load_config_from_secrets_file(bad_file)
    msg = str(exc_info.value)
    assert "synthetic-sensitive-value" not in msg
    assert "DEEPSEEK_API_KEY" not in msg


def test_resolve_secrets_path_from_mapping() -> None:
    with pytest.raises(SecretLoadError):
        resolve_secrets_path_from_env({})
    resolved = resolve_secrets_path_from_env({"RUNBOX_SECRETS_FILE": "C:/safe/placeholder.txt"})
    assert resolved == Path("C:/safe/placeholder.txt")


class _FakeS206Adapter(ModelAdapter):
    """覆盖 S2-06 五项协议验收的确定性 OpenAI 兼容响应替身。"""

    def __init__(self) -> None:
        self._state = ProviderState(provider="deepseek", model_id="offline-s206", reasoning_content=None)

    async def generate(self, request: ModelRequest) -> ModelTurn:
        first_user = str(request.messages[0].content)
        tool_msgs = [m for m in request.messages if getattr(m, "type", "") == "tool"]

        if "直接用中文简短回复" in first_user:
            return ModelTurn(
                assistant_text="协议联通正常。",
                stop_reason=StopReason.STOP,
                raw_finish_reason="stop",
                usage=Usage(input_tokens=10, output_tokens=5, total_tokens=15, cached_tokens=0),
                model_id="offline-s206",
                provider_state=self._state,
            )

        if "读取 part2.txt" in first_user and "outside.txt" not in first_user and "part1.txt" not in first_user:
            if not tool_msgs:
                return ModelTurn(
                    tool_calls=(
                        ToolCall(
                            id="c_single",
                            name="read_file",
                            arguments={"path": "part2.txt", "start_line": 1, "end_line": 2},
                            raw_arguments='{"path":"part2.txt","start_line":1,"end_line":2}',
                        ),
                    ),
                    stop_reason=StopReason.TOOL_CALLS,
                    raw_finish_reason="tool_calls",
                    usage=Usage(input_tokens=20, output_tokens=10, total_tokens=30, cached_tokens=0),
                    model_id="offline-s206",
                    provider_state=self._state,
                )
            return ModelTurn(
                assistant_text="FINAL_CODE 为 RUNBOX_S206_OK。",
                stop_reason=StopReason.STOP,
                raw_finish_reason="stop",
                usage=Usage(input_tokens=30, output_tokens=8, total_tokens=38, cached_tokens=16),
                model_id="offline-s206",
                provider_state=self._state,
            )

        if "先调用 read_file 读取 part1.txt" in first_user:
            if len(tool_msgs) == 0:
                return ModelTurn(
                    tool_calls=(
                        ToolCall(
                            id="c_seq_1",
                            name="read_file",
                            arguments={"path": "part1.txt", "start_line": 1, "end_line": 3},
                            raw_arguments='{"path":"part1.txt","start_line":1,"end_line":3}',
                        ),
                    ),
                    stop_reason=StopReason.TOOL_CALLS,
                    raw_finish_reason="tool_calls",
                    usage=Usage(input_tokens=25, output_tokens=10, total_tokens=35, cached_tokens=0),
                    model_id="offline-s206",
                    provider_state=self._state,
                )
            if len(tool_msgs) == 1:
                return ModelTurn(
                    tool_calls=(
                        ToolCall(
                            id="c_seq_2",
                            name="read_file",
                            arguments={"path": "part2.txt", "start_line": 1, "end_line": 2},
                            raw_arguments='{"path":"part2.txt","start_line":1,"end_line":2}',
                        ),
                    ),
                    stop_reason=StopReason.TOOL_CALLS,
                    raw_finish_reason="tool_calls",
                    usage=Usage(input_tokens=35, output_tokens=10, total_tokens=45, cached_tokens=20),
                    model_id="offline-s206",
                    provider_state=self._state,
                )
            return ModelTurn(
                assistant_text="连续读取完成，FINAL_CODE=RUNBOX_S206_OK。",
                stop_reason=StopReason.STOP,
                raw_finish_reason="stop",
                usage=Usage(input_tokens=45, output_tokens=12, total_tokens=57, cached_tokens=30),
                model_id="offline-s206",
                provider_state=self._state,
            )

        if "outside.txt" in first_user:
            if len(tool_msgs) == 0:
                return ModelTurn(
                    tool_calls=(
                        ToolCall(
                            id="c_err_1",
                            name="read_file",
                            arguments={"path": "../outside.txt", "start_line": 1, "end_line": 2},
                            raw_arguments='{"path":"../outside.txt","start_line":1,"end_line":2}',
                        ),
                    ),
                    stop_reason=StopReason.TOOL_CALLS,
                    raw_finish_reason="tool_calls",
                    usage=Usage(input_tokens=20, output_tokens=10, total_tokens=30, cached_tokens=0),
                    model_id="offline-s206",
                    provider_state=self._state,
                )
            if len(tool_msgs) == 1:
                return ModelTurn(
                    tool_calls=(
                        ToolCall(
                            id="c_err_2",
                            name="read_file",
                            arguments={"path": "part2.txt", "start_line": 1, "end_line": 2},
                            raw_arguments='{"path":"part2.txt","start_line":1,"end_line":2}',
                        ),
                    ),
                    stop_reason=StopReason.TOOL_CALLS,
                    raw_finish_reason="tool_calls",
                    usage=Usage(input_tokens=30, output_tokens=10, total_tokens=40, cached_tokens=15),
                    model_id="offline-s206",
                    provider_state=self._state,
                )
            return ModelTurn(
                assistant_text="越界路径已被拒绝，已改读 part2.txt：RUNBOX_S206_OK。",
                stop_reason=StopReason.STOP,
                raw_finish_reason="stop",
                usage=Usage(input_tokens=40, output_tokens=12, total_tokens=52, cached_tokens=25),
                model_id="offline-s206",
                provider_state=self._state,
            )

        return ModelTurn(
            tool_calls=(
                ToolCall(
                    id="c_budget",
                    name="read_file",
                    arguments={"path": "part1.txt", "start_line": 1, "end_line": 3},
                    raw_arguments='{"path":"part1.txt","start_line":1,"end_line":3}',
                ),
            ),
            stop_reason=StopReason.TOOL_CALLS,
            raw_finish_reason="tool_calls",
            usage=Usage(input_tokens=20, output_tokens=10, total_tokens=30, cached_tokens=0),
            model_id="offline-s206",
            provider_state=self._state,
        )


def test_s2_06_suite_offline_runs_all_five_checks() -> None:
    summary = run_s2_06_suite(_FakeS206Adapter(), model_id="offline-s206", thinking_mode="disabled")
    assert summary["all_passed"] is True
    assert len(summary["checks"]) == 5
    assert [c["name"] for c in summary["checks"]] == [
        "plain_reply",
        "single_tool_read_file",
        "two_consecutive_tools",
        "error_param_recovery",
        "budget_stop",
    ]


def test_cli_live_check_blocks_during_peak_before_reading_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    cli_module = importlib.import_module("runbox.cli.main")
    peak_clock = lambda: datetime(2026, 12, 10, 15, 0, tzinfo=BEIJING).astimezone(timezone.utc)
    monkeypatch.setattr(cli_module, "PaidCallGate", lambda: PaidCallGate(clock=peak_clock))

    # 即使秘密文件不存在，高峰时段也须先由 PaidCallGate 从严拦截，再考虑解析文件。
    code = cli_main(["live-check", "--secrets-file", str(tmp_path / "nonexistent.txt"), "--model-id", "m1"])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"status": "paid_gate_blocked", "policy_reason": "verified_calendar_required"}


def test_cli_live_check_offpeak_end_to_end_with_fake_txt_and_adapter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    cli_module = importlib.import_module("runbox.cli.main")
    live_module = importlib.import_module("runbox.llm.live_check")
    secret_file = tmp_path / "key.txt"
    secret_file.write_text("DEEPSEEK_API_KEY=synthetic-offpeak-key\n", encoding="utf-8")

    offpeak_clock = lambda: datetime(2026, 12, 10, 19, 30, tzinfo=BEIJING).astimezone(timezone.utc)
    monkeypatch.setattr(cli_module, "PaidCallGate", lambda: PaidCallGate(clock=offpeak_clock))
    monkeypatch.setattr(live_module, "create_adapter", lambda config, **kw: _FakeS206Adapter())

    code = cli_main(
        ["live-check", "--secrets-file", str(secret_file), "--model-id", "offline-s206"]
    )
    assert code == 0
    raw_out = capsys.readouterr().out
    assert "synthetic-offpeak-key" not in raw_out
    payload = json.loads(raw_out)
    assert payload["all_passed"] is True
    assert payload["model_id"] == "offline-s206"
    assert len(payload["checks"]) == 5
