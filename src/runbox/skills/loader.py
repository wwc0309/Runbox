"""只索引受信名称与摘要，按需把技能资源带到工作区。"""

from pathlib import Path

import yaml
from pydantic import Field

from runbox.domain.models import DomainModel
from runbox.workspace.files import ToolFailure, safe_path, write_bytes

ROOT = Path(__file__).parent
NAMES = ("badcase_attribution", "regression_gate")


class SkillInfo(DomainModel):
    """可信目录条目。工具依赖只用于核对，不能改变权限。"""

    name: str
    version: str
    summary: str = Field(min_length=1, max_length=120)
    required_tools: list[str]
    resources: list[str]


class LoadSkill(DomainModel):
    """仅接受已登记的技能名，不接收资源路径。"""

    name: str = Field(min_length=1, description="要加载的技能目录名，如 badcase_attribution 或 regression_gate；错名将返回可用技能列表")


def metadata(name):
    """逐行解析头部，在结束分隔符处停止。

    Args:
        name: 受信候选名。
    Returns:
        目录条目。
    Raises:
        ToolFailure: 未知技能或清单不符。
    """
    if name not in NAMES:
        raise ToolFailure("unknown_skill", "可用技能：" + "、".join(NAMES), available=list(NAMES))
    with (ROOT / name / "SKILL.md").open(encoding="utf-8") as stream:
        if stream.readline().strip() != "---":
            raise ToolFailure("invalid_skill", "请检查技能头部")
        lines = []
        for line in stream:
            if line.strip() == "---":
                break
            lines.append(line)
        else:
            raise ToolFailure("invalid_skill", "缺少头部结束标记")
    info = SkillInfo.model_validate(yaml.safe_load("".join(lines)))
    if info.name != name or any(Path(x).name != x or x in ("", ".", "..") for x in info.resources):
        raise ToolFailure("invalid_skill", "请检查技能身份和资源名")
    return info


def catalog():
    """生成顺序稳定的精简前缀。

    Args:
        无: 仅遍历内置名称。
    Returns:
        不包含正文的摘要列表。
    Raises:
        ToolFailure: 技能未正确安装。
    """
    return [metadata(n).model_dump(include={"name", "version", "summary"}) for n in NAMES]


def load_skill(args, context):
    """仅复制清单文件并返回受控相对路径。

    Args:
        args: 加载参数。
        context: 任务工作区。
    Returns:
        技能正文与资源清单。
    Raises:
        ToolFailure: 名称非法或资源越界。
    """
    info = metadata(args.name)
    folder = ROOT / info.name
    paths = []
    for item in info.resources:
        relative = f"skills/{info.name}/{item}"
        # 防止资源目录重定向到候选或输入文件。
        if safe_path(context.workspace_root, relative, exists=False) != context.workspace_root / relative:
            raise PermissionError()
        write_bytes(context.workspace_root, relative, safe_path(folder, item).read_bytes())
        paths.append(relative)
    body = (folder / "SKILL.md").read_text(encoding="utf-8").split("\n---\n", 1)[1]
    return {**info.model_dump(), "resources": paths, "body": body}
