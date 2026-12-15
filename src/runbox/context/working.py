"""可持久化的显式计划、有界工作记忆和修订进展指纹。"""

import json
from typing import Literal

from pydantic import Field

from runbox.domain.models import DomainModel
from runbox.evalops.evidence import PATCH, REPORT
from runbox.runtime.loop import AgentLoopState, initial_state
from runbox.workspace.files import digest, safe_path


class PlanStep(DomainModel):
    """每步具有稳定身份，证据引用与修订次数由宿主推进。"""

    step_id: str
    goal: str
    status: Literal["pending", "in_progress", "done", "blocked"] = "pending"
    evidence_refs: list[str] = Field(default_factory=list, max_length=12)
    revision_count: int = Field(default=0, ge=0)


class TaskPlan(DomainModel):
    """显式列出产出、审计和最终交付三项依赖。"""

    steps: list[PlanStep] = Field(min_length=3, max_length=3)


class WorkingMemory(DomainModel):
    """仅保留当前版本的有限元数据，不把正文复制进前缀。"""

    skills: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=2)
    artifacts: dict[str, str] = Field(default_factory=dict, max_length=10)
    audit_version: str = ""
    verdict: str = ""
    verification: str = "pending"


class PEVState(AgentLoopState):
    """继承基础执行图的消息与物理计数通道，新增可序列化计划、工作记忆与审计字段。"""

    state_version: int
    manifest: dict
    plan: dict
    working_memory: dict
    audit_report: dict
    receipts: dict
    revisions: int
    fingerprints: dict
    diff: dict


def initial_pev_state(prompt, context, manifest):
    """同步初始化所有新增通道。

    Args:
        prompt: 任务目标。
        context: 任务上下文。
        manifest: 冻结凭据。
    Returns:
        可直接提交给图的完整状态。
    Raises:
        ValueError: 跨任务清单。
    """
    if manifest["task_id"] != context.task_id:
        raise ValueError("任务不匹配")
    return PEVState(**initial_state(prompt, context), state_version=1, manifest=manifest, plan={},
                    working_memory=WorkingMemory().model_dump(mode="json"), audit_report={}, receipts={},
                    revisions=0, fingerprints={}, diff={})


def current_hashes(context, manifest):
    """刷新可修改的交付物摘要，原始证据在审计和验证时独立重算。

    Args:
        context: 任务上下文。
        manifest: 冻结凭据。
    Returns:
        有界版本字典。
    Raises:
        无: 缺失或不可读文件留待验证节点驳回。
    """
    hashes = dict(manifest["sha256"])
    for key in (REPORT, PATCH):
        try:
            path = safe_path(context.workspace_root, key)
            if path.stat().st_size <= 1048576:
                hashes[key] = digest(path.read_bytes())
        except OSError:
            continue
    return hashes


def fingerprint(hashes, report):
    """忽略措辞与调用编号，按未解决证据位置和版本识别往复。

    Args:
        hashes: 产物摘要。
        report: 最新审计。
    Returns:
        稳定摘要。
    Raises:
        无: 输入为宿主 JSON。
    """
    unresolved = sorted({json.dumps({k: v for k, v in item.items() if k != "issue"}, sort_keys=True)
                         for item in report.get("discrepancies", [])})
    return digest(json.dumps([hashes, unresolved], sort_keys=True).encode())
