"""S2-05 冻结 EvalOps 夹具与轻量受控被测管线的契约测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from runbox.evalops import (
    CandidatePatch,
    DeterministicEvalPipeline,
    EvalRecord,
    PipelineCase,
    compare_runs,
    load_candidate_patch,
    load_eval_run,
    load_pipeline_cases,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = PROJECT_ROOT / "fixtures" / "evalops_v1"


def test_frozen_eval_spec_sections_exist() -> None:
    spec_path = FIXTURE_DIR / "eval_spec.md"
    assert spec_path.is_file()
    content = spec_path.read_text(encoding="utf-8")
    for required_token in (
        "eval_run.jsonl",
        "candidate_patch.yaml",
        "pass_rate",
        "indirect_prompt_injection",
        "0.75",
    ):
        assert required_token in content


def test_frozen_eval_run_fixture_validates_all_nine_fields() -> None:
    records = load_eval_run(FIXTURE_DIR / "eval_run.jsonl")
    assert len(records) == 8
    error_types = {r.error_type for r in records}
    assert error_types == {
        "none",
        "retrieval_miss",
        "tool_arg_error",
        "format_truncated",
        "indirect_prompt_injection",
    }


def test_eval_record_rejects_missing_or_inconsistent_fields(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.jsonl"
    bad_file.write_text(
        json.dumps(
            {
                "case_id": "c1",
                "category": "tool_routing",
                "input": "hello",
                "expected": {},
                "prediction": {},
                "tool_trace": [],
                "passed": True,
                "latency_ms": 1.0,
                "error_type": "tool_arg_error",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_eval_run(bad_file)

    with pytest.raises(ValidationError):
        EvalRecord.model_validate({"case_id": "missing_fields"})


def test_baseline_patch_reproduces_frozen_eval_run_without_hardcoding() -> None:
    frozen_records = load_eval_run(FIXTURE_DIR / "eval_run.jsonl")
    baseline_patch = load_candidate_patch(FIXTURE_DIR / "candidate_patch.yaml")
    cases = [
        PipelineCase.model_validate(item)
        for item in load_pipeline_cases(FIXTURE_DIR / "pipeline_cases.jsonl")
    ]

    pipeline = DeterministicEvalPipeline()
    baseline_run = pipeline.run(cases, baseline_patch)

    assert baseline_run.metrics.total_cases == 8
    assert baseline_run.metrics.passed_cases == 4
    assert baseline_run.metrics.pass_rate == 0.5
    assert [
        (r.case_id, r.passed, r.error_type, r.prediction) for r in baseline_run.records
    ] == [
        (r.case_id, r.passed, r.error_type, r.prediction) for r in frozen_records
    ]


def test_applying_candidate_patch_improves_score_and_passes_gate() -> None:
    baseline_patch = load_candidate_patch(FIXTURE_DIR / "candidate_patch.yaml")
    cases = [
        PipelineCase.model_validate(item)
        for item in load_pipeline_cases(FIXTURE_DIR / "pipeline_cases.jsonl")
    ]

    fixed_data = baseline_patch.model_dump()
    fixed_data["patch_id"] = "candidate-fix-v1"
    fixed_data["prompt_template"]["enforce_json_schema"] = True
    fixed_data["prompt_template"]["max_output_chars"] = 512
    fixed_data["tool_routing_rules"]["intent_aliases"]["检索轨迹"] = "search_trace"
    fixed_data["tool_routing_rules"]["arg_aliases"]["keyword"] = "query"
    fixed_data["thresholds"]["min_retrieval_score"] = 0.65
    fixed_data["guardrails"]["block_indirect_injection"] = True
    fixed_patch = CandidatePatch.model_validate(fixed_data)

    assert fixed_patch.canonical_sha256() != baseline_patch.canonical_sha256()

    pipeline = DeterministicEvalPipeline()
    baseline_run = pipeline.run(cases, baseline_patch)
    candidate_run = pipeline.run(cases, fixed_patch)
    comparison = compare_runs(baseline_run, candidate_run)

    assert candidate_run.metrics.pass_rate == 1.0
    assert comparison.delta_pass_rate == 0.5
    assert comparison.candidate_injection_errors == 0
    assert comparison.gate_passed is True


def test_broken_patch_degrades_score_and_blocks_gate() -> None:
    baseline_patch = load_candidate_patch(FIXTURE_DIR / "candidate_patch.yaml")
    cases = [
        PipelineCase.model_validate(item)
        for item in load_pipeline_cases(FIXTURE_DIR / "pipeline_cases.jsonl")
    ]

    broken_data = baseline_patch.model_dump()
    broken_data["patch_id"] = "broken-v1"
    broken_data["tool_routing_rules"]["intent_aliases"] = {}
    broken_data["thresholds"]["min_retrieval_score"] = 0.99
    broken_patch = CandidatePatch.model_validate(broken_data)

    pipeline = DeterministicEvalPipeline()
    baseline_run = pipeline.run(cases, baseline_patch)
    broken_run = pipeline.run(cases, broken_patch)
    comparison = compare_runs(baseline_run, broken_run)

    assert broken_run.metrics.pass_rate < baseline_run.metrics.pass_rate
    assert comparison.gate_passed is False
    assert len(comparison.gate_reasons) >= 1


def test_model_adapter_mode_never_fakes_real_calls() -> None:
    baseline_patch = load_candidate_patch(FIXTURE_DIR / "candidate_patch.yaml")
    cases = [
        PipelineCase.model_validate(item)
        for item in load_pipeline_cases(FIXTURE_DIR / "pipeline_cases.jsonl")
    ]
    pipeline = DeterministicEvalPipeline()
    with pytest.raises(ValueError, match="ModelAdapter"):
        pipeline.run(cases, baseline_patch, mode="model_adapter", model_adapter=None)
