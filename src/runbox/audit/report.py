"""结构化审计契约与任务内证据指针校验。"""

import json
from typing import Literal

from pydantic import Field, model_validator

from runbox.domain.models import DomainModel
from runbox.evalops.evidence import RUN
from runbox.llm.openai_compatible import unique_pairs


class Discrepancy(DomainModel):
    """一个未解决差异必须绑定当前任务中的真实文件和可定位片段。"""

    issue: str = Field(min_length=1, max_length=300)
    file_path: str = Field(min_length=1, max_length=160)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    case_id: str | None = Field(default=None, max_length=100)
    start_line: int | None = Field(default=None, ge=1, strict=True)
    end_line: int | None = Field(default=None, ge=1, strict=True)


class AuditReport(DomainModel):
    """结论、严重度、未解决问题和全量同版摘要组成不可分割的回执。"""

    task_id: str
    verdict: Literal["pass", "fail", "audit_unavailable"]
    severity: Literal["none", "low", "high", "critical"]
    discrepancies: list[Discrepancy] = Field(max_length=8)
    audited_artifacts: dict[str, str]

    @model_validator(mode="after")
    def coherent(self):
        """防止自相矛盾的结论。

        Args:
            无: 使用当前报告。
        Returns:
            一致的报告。
        Raises:
            ValueError: 失败无证据或通过仍有争议。
        """
        if (self.verdict == "fail") != bool(self.discrepancies):
            raise ValueError("差异与结论不一致")
        if (self.verdict == "pass") != (self.severity == "none"):
            raise ValueError("严重度与结论不一致")
        return self


def validate_report(text, task_id, files, hashes):
    """以宿主快照为准校验每个指针。

    Args:
        text: 模型输出。
        task_id: 宿主身份。
        files: 快照。
        hashes: 预期摘要。
    Returns:
        通过范围检查的审计报告。
    Raises:
        ValueError: 摘要或证据范围不匹配。
    """
    report = AuditReport.model_validate(json.loads(text, object_pairs_hook=unique_pairs))
    if report.task_id != task_id or report.audited_artifacts != hashes:
        raise ValueError("任务或版本不符")
    for item in report.discrepancies:
        path = item.file_path
        if not item.issue.strip() or hashes.get(path) != item.sha256 or path.endswith(".png"):
            raise ValueError("缺少有效文本证据")
        lines = files[path].decode("utf-8").splitlines()
        first, last = item.start_line, item.end_line
        if first is not None or last is not None:
            if not first or not last or not first <= last <= len(lines) or last - first >= 100:
                raise ValueError("行段越界")
            lines = lines[first - 1:last]
            if not "".join(lines).strip():
                raise ValueError("空引文")
        elif not item.case_id:
            raise ValueError("缺少定位")
        if item.case_id is not None:
            if path != RUN or not any(json.loads(s)["case_id"] == item.case_id for s in lines if s.strip()):
                raise ValueError("样本不存在或不在指定行段")
    return report
