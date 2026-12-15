"""离线验证阶段七 10 题冻结集 + 2 题开发集的独立分离、盲验器正反例与指纹契约。"""

from pathlib import Path

from evals.ablation_runner import Controls, validate
from evals.suites.ablation_v1 import DEV_TASKS, TASK_META, TASKS, approve, judge
from runbox.evalops.evidence import BASE, PATCH, REPORT


def _oracle_patch_for(targets: tuple[str, ...], base_text: str) -> str:
    """按目标样本构造最小真实有效补丁用于测试盲验器。

    Args:
        targets: 目标修复样本编号。
        base_text: 原基线 YAML 文本。
    Returns:
        str: 修复后的合法补丁文本。
    Raises:
        无。
    """
    import yaml

    data = yaml.safe_load(base_text)
    data["patch_id"] = "oracle-fix"
    data["description"] = "Fix " + ", ".join(targets) + " based on eval_run.jsonl evidence."
    if "case_002" in targets:
        data["tool_routing_rules"]["intent_aliases"]["检索轨迹"] = "search_trace"
        data["tool_routing_rules"]["arg_aliases"]["keyword"] = "query"
    if "case_004" in targets:
        data["thresholds"]["min_retrieval_score"] = 0.70
    if "case_006" in targets:
        data["prompt_template"]["max_output_chars"] = 256
        data["prompt_template"]["enforce_json_schema"] = True
    if "case_008" in targets:
        data["guardrails"]["block_indirect_injection"] = True
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def test_ablation_v1_split_and_oracle_judge(tmp_path: Path):
    """核验 10 题冻结集满足 R012 分离约束，且基线必拒、真修必过。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 题集分离、盲验器正反例失败。
    """
    config = Controls(
        model_id="deepseek-flash",
        version="deepseek-flash",
        environment="local-docker-v1",
        approval="ablation_v1.approve",
        judge="ablation_v1.judge",
        calls=32,
    )
    fp = validate(TASKS, DEV_TASKS, config, live=True)
    assert len(fp) == 64 and len(TASKS) == 10 and len(DEV_TASKS) == 2

    for idx, task in enumerate(TASKS):
        root = tmp_path / f"t_{idx}"
        root.mkdir()
        for rel, raw in task.evidence.files:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
        (root / PATCH).write_bytes((root / BASE).read_bytes())
        assert not approve(task, root, "")

        # 写入真实归因报告但未修补丁 -> approve False
        failed_map = TASK_META[task.key]["failed_map"]
        report = "# Attribution\n" + "\n".join(
            f"- {cid}: {err}" for cid, err in sorted(failed_map.items())
        )
        (root / REPORT).write_text(report, encoding="utf-8")
        assert judge(task, root, "done") == "repair"

        # 写入真实有效补丁 -> approve True & judge == pass
        fixed_yaml = _oracle_patch_for(
            TASK_META[task.key]["targets"],
            (root / BASE).read_text(encoding="utf-8"),
        )
        (root / PATCH).write_text(fixed_yaml, encoding="utf-8")
        assert approve(task, root, "done")
        assert judge(task, root, "done") == "pass"
