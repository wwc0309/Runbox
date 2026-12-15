"""在七工具固定顺序上叠加文件保护、技能加载和独立委派入口。"""

from pydantic import Field

from runbox.domain import ToolSpec
from runbox.domain.models import DomainModel
from runbox.evalops.evidence import BASE, PATCH, RUN, SPEC
from runbox.runtime.tools import workspace_sandbox_registry
from runbox.skills.loader import LoadSkill, load_skill
from runbox.workspace import files


class Delegate(DomainModel):
    """委派目标由宿主指定，禁止夹带父上下文、判决或参数。"""


class GuardedWrite(files.WriteFileArgs):
    """覆写已有候选时必须显式提交当前摘要。"""

    expected_sha256: str | None = Field(default=None, description="覆写已有候选文件时必须先 read_file 获取并传入当前完整 sha256")


def check_target(args, context):
    """检查解析后的真实相对路径，阻断别名和过期写入。

    Args:
        args: 写入或补丁参数。
        context: 当前任务。
    Returns:
        None，合法时放行。
    Raises:
        ToolFailure: 受保护或摘要不符。
    """
    root = context.workspace_root
    path = files.safe_path(root, args.path, exists=False)
    key = path.relative_to(root).parts[0].rstrip(" .").casefold()
    if key in (RUN, SPEC, BASE, "task1", "baseline_analysis", "skills", ".runbox"):
        raise files.ToolFailure("path_denied", "请保留原始输入、基线、技能和生产者产物")
    if key == PATCH or getattr(args, "expected_sha256", None):
        if not path.is_file() or args.expected_sha256 != files.digest(path.read_bytes()):
            raise files.ToolFailure("hash_mismatch", "请 read_file 后携带最新 expected_sha256")


def write_file(args, context):
    """检查后原子写入。

    Args:
        args: 完整文件及可选摘要。
        context: 当前任务。
    Returns:
        写入回执。
    Raises:
        ToolFailure: 保护策略拒绝。
    """
    check_target(args, context)
    return files.write_file(args, context)


def apply_patch(args, context):
    """在替换唯一子串前检查保护范围。

    Args:
        args: 精确替换参数。
        context: 当前任务。
    Returns:
        更新回执。
    Raises:
        ToolFailure: 策略拒绝或版本冲突。
    """
    check_target(args, context)
    return files.apply_patch(args, context)


def require_node(args, context):
    """拒绝绕过图节点直接委派。

    Args:
        args: 空参数。
        context: 当前任务。
    Returns:
        无，直接执行总被拒绝。
    Raises:
        ToolFailure: 缺少父图预算控制。
    """
    raise files.ToolFailure("audit_node_required", "请单独调用 delegate_audit")


class WorkspaceAPI:
    """通过显式依赖注入更换写策略，保持原有读接口和参数契约。"""

    ReadFileArgs = files.ReadFileArgs
    ListFilesArgs = files.ListFilesArgs
    SearchFilesArgs = files.SearchFilesArgs
    ApplyPatchArgs = files.ApplyPatchArgs
    WriteFileArgs = GuardedWrite
    read_file = files.read_file
    list_files = files.list_files
    search_files = files.search_files
    write_file = write_file
    apply_patch = apply_patch


def evalops_tools_registry(executor=None):
    """按固定顺序追加两个工具。

    Args:
        executor: 受控脚本执行器。
    Returns:
        九工具注册表。
    Raises:
        ValueError: 声明与处理器不匹配。
    """
    registry = workspace_sandbox_registry(executor, workspace_api=WorkspaceAPI)
    for name, args, handler, permission, description in (
        ("load_skill", LoadSkill, load_skill, "workspace_write", "按技能名称渐进加载可信 SOP 正文并复制模板与脚本；需要归因或门禁规范时先调用；错名将返回可用技能目录"),
        ("delegate_audit", Delegate, require_node, "read_only", "委派独立只读审计子代理核验归因与补丁的同版 SHA-256 证据；必须空参且单独调用，禁止与其它工具混批"),
    ):
        spec = ToolSpec(name=name, description=description, parameters=args.model_json_schema(),
                        permission=permission)
        registry.register(spec, args, handler)
    return registry
