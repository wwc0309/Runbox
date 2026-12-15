"""在只读快照中统计失败样本，生成标准四项统计与归因交付。"""

import csv
import json
from collections import Counter
from pathlib import Path

import matplotlib.pyplot as plt

inputs = Path("/input")
out = Path("/output")
assert "pass_rate" in (inputs / "eval_spec.md").read_text(encoding="utf-8")
records = [json.loads(s) for s in (inputs / "eval_run.jsonl").read_text(encoding="utf-8").splitlines() if s.strip()]
assert records and len({r["case_id"] for r in records}) == len(records)
assert all(type(r["passed"]) is bool and r["passed"] == (r["error_type"] == "none") for r in records)
passed = sum(r["passed"] for r in records)
# 分母是全体样本，错因计数仅包含失败记录。
counts = Counter(r["error_type"] for r in records if not r["passed"])
assert sum(counts.values()) + passed == len(records)
metrics = dict(total_cases=len(records), passed_cases=passed, pass_rate=passed / len(records), error_counts=counts)
(out / "metrics.json").write_text(json.dumps(metrics, sort_keys=True), encoding="utf-8")
with (out / "failure_distribution.csv").open("w", encoding="utf-8", newline="") as stream:
    writer = csv.writer(stream)
    writer.writerow(["error_type", "count"])
    writer.writerows(sorted(counts.items()))
plt.bar(list(counts), list(counts.values()))
plt.xticks(rotation=25, ha="right")
plt.tight_layout()
plt.savefig(out / "failure_distribution.png")
plt.close()
report = f"# 构造样本归因\n根据 eval_run.jsonl 和 eval_spec.md，{len(records)} 条中通过 {passed} 条，通过率 {metrics['pass_rate']}。\n"
report += "\n".join(f"- {key}: {value}" for key, value in sorted(counts.items()))
(out / "report.md").write_text(report + "\n仅描述样本分布，因果和修复效果待验证。\n", encoding="utf-8")
