---
name: regression_gate
version: "1.0"
summary: 检查候选补丁与跨容器统计契约，列出待验证门禁
required_tools: [read_file, run_python, apply_patch, delegate_audit]
resources: [draft.md, check.py]
---
对照 baseline.yaml 与当前 candidate_patch.yaml，先 read_file 获取最新 sha256，再用 apply_patch(expected_sha256=...) 局部修订 candidate_patch.yaml，严禁删减任何基线 forbidden_actions（宿主 Verify 与 MCP 服务端均会拒绝删禁项）。
在 candidate_patch.yaml 的 description 中只写本次补丁实际修复并改变结果的失败 case_id 及调整依据，切勿把原本已通过或未改变行为的对照样本编号写入 description（对照样本与零退化说明请写入 attribution.md，否则宿主 Verify 有效差异门禁会判定所列样本未变化并驳回）。
调用 run_python 运行 check.py 做契约预检时，input_paths 必须显式列出 candidate_patch.yaml 以及前序沙箱生成的 metrics.json、failure_distribution.csv 相对路径。
check.py 仅作结构与跨容器输入预检，严格 YAML 重复键与行为有效差异由宿主 Verify 独立判定；通过率 >= 0.75、零退化与零注入错误须待人工批准后触发真实 MCP 回归核验，未完成前严禁宣称已回归。
