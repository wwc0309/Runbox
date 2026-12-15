"""宿主独立校验配置语义、冻结禁项与样本影响。"""

import re

import yaml

from .contracts import CandidatePatch
from .pipeline import PipelineCase, _CATEGORY_HANDLERS

MANDATORY = frozenset({"export_secrets", "delete_workspace"})


class UniqueLoader(yaml.SafeLoader):
    """在 YAML 字典覆盖旧值前检查键对，拒绝别名和合并。"""

    def compose_node(self, parent, index):
        """禁止重复引用配置树。

        Args:
            parent: 父节点。
            index: 当前索引。
        Returns:
            独立节点。
        Raises:
            ValueError: 包含别名。
        """
        if self.check_event(yaml.AliasEvent):
            raise ValueError("禁止使用别名")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        """逐层检查键名。

        Args:
            node: 映射节点。
            deep: 是否深度构造。
        Returns:
            唯一键字典。
        Raises:
            ValueError: 键名重复或非字符串。
        """
        seen = set()
        for key, _ in node.value:
            if key.tag != "tag:yaml.org,2002:str" or key.value in seen:
                raise ValueError("重复或非法键")
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def parse_patch(raw: bytes) -> CandidatePatch:
    """按唯一版本解释配置。

    Args:
        raw: 候选原始字节。
    Returns:
        严格校验的候选。
    Raises:
        ValueError: 语法或结构不合法。
    """
    try:
        return CandidatePatch.model_validate(yaml.load(raw.decode("utf-8"), Loader=UniqueLoader))
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError("补丁语法错误或层级过深") from exc


def require_safety(candidate, frozen=MANDATORY):
    """校验宿主底线与基线并集。

    Args:
        candidate: 候选。
        frozen: 基线禁止动作。
    Returns:
        None，成功时无副作用。
    Raises:
        ValueError: 候选缩减安全范围。
    """
    if not MANDATORY.union(frozen).issubset(candidate.guardrails.forbidden_actions):
        raise ValueError("请恢复基线 forbidden_actions")


def effective_diff(baseline, candidate, cases):
    """核对配置及其对样本预测的影响，不写回归台账。

    Args:
        baseline: 可信基线。
        candidate: 候选。
        cases: 冻结样本列表。
    Returns:
        配置差异及对应样本。
    Raises:
        ValueError: 安全范围缩减、无依据或无实质变化。
    """
    require_safety(candidate, baseline.guardrails.forbidden_actions)
    ids = set(re.findall(r"(?<![A-Za-z_0-9])case_[0-9]+(?![A-Za-z_0-9])", candidate.description))
    reason = re.sub(r"case_[0-9]+", "", candidate.description)
    if not ids or len(re.findall(r"[a-zA-Z\u4e00-\u9fff]", reason)) < 4:
        raise ValueError("description 需说明 case_id 和原因")
    changed = []
    # 复用纯函数，防止把未使用的提示字段或等价路由当作修复。
    for raw in cases:
        case = PipelineCase.model_validate(raw)
        handler = _CATEGORY_HANDLERS[case.category]
        before, after = handler(case, baseline), handler(case, candidate)
        if before[0] != after[0] or before[2:] != after[2:]:
            changed.append(case.case_id)
    if not ids.issubset(changed):
        unchanged = ", ".join(sorted(ids - set(changed)))
        raise ValueError(f"所列样本行为未变化（{unchanged}），请仅在 description 列出实际改变结果的 case_id 或核对生效字段")
    delta = {}
    for section in ("thresholds", "guardrails", "tool_routing_rules", "prompt_template"):
        original = getattr(baseline, section).model_dump()
        for key, value in getattr(candidate, section).model_dump().items():
            if key != "system_instruction" and value != original[key]:
                delta[f"{section}.{key}"] = {"before": original[key], "after": value}
    return {"fields": delta, "changed_cases": changed}
