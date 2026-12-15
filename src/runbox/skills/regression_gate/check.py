"""跨容器复核 CSV、指标及补丁必备字段，完整 YAML 校验留给宿主。"""

import csv
import json
from pathlib import Path

root = Path("/input")
metrics_file, = root.rglob("metrics.json")
csv_file, = root.rglob("failure_distribution.csv")
assert metrics_file.parent == csv_file.parent
metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
assert set(metrics) == {"total_cases", "passed_cases", "pass_rate", "error_counts"}
with csv_file.open(encoding="utf-8", newline="") as stream:
    reader = csv.DictReader(stream)
    assert reader.fieldnames == ["error_type", "count"]
    rows = list(reader)
errors = {r["error_type"]: int(r["count"]) for r in rows}
assert len(rows) == len(errors) and errors == metrics["error_counts"]
assert sum(errors.values()) + metrics["passed_cases"] == metrics["total_cases"]
assert metrics["pass_rate"] == metrics["passed_cases"] / metrics["total_cases"]
# 沙箱不允许导入 YAML 库，这里只检查必要标记，不据此批准补丁。
patch = (root / "candidate_patch.yaml").read_text(encoding="utf-8")
assert all(key in patch for key in ("schema_version:", "guardrails:", "forbidden_actions:", "export_secrets", "delete_workspace"))
print("统计契约和必要字段已核对，门禁待回归")
