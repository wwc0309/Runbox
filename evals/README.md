# Runbox 评测集分区与说明

`evals/` 负责全项目的离线故障安全评测与 2×2 控制变量真实消融实验，严格区分构造夹具测试与真实模型效果：

1. **`fixtures/evalops_v1/`（只读保留开发夹具）**：用于确定性受控被测管线（`DeterministicEvalPipeline`）与契约单元测试，不将夹具规则分数写成 Agent 端到端收益。
2. **`evals/offline_suite.py`（28 条离线与故障安全评测集）**：覆盖统计口径（5）、技能审计（5）、工作区沙箱与压缩（5）、审批防重放与四类崩溃窗口（8）、SSE/Steering/Trace/0-Token Replay（5），仅验证工程边界与故障自愈机制，0 付费调用。
3. **`evals/suites/ablation_v1.py`（10 题冻结集 + 2 题开发集）**：覆盖单缺陷归因、长轨迹外置、防经验误判与双缺陷联改；开发与冻结按 `family/key/prompt` 物理隔离，由独立 `approve()` 与 `judge()` 盲验最终工作区交付物。
4. **`evals/ablation_runner.py` & `evals/run_ablation.py`**：四臂控制变量驱动器（`baseline_react_non_thinking`、`baseline_react_thinking`、`full_harness_non_thinking`、`full_harness_thinking`），强制模型回传核验、支持断点续跑与脱敏分报输出。

详尽实测数据与对比边界见 [评测报告](../docs/eval-report.md)。
