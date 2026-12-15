"""在可信生产者完成后立即核验并封存输入、产物和执行身份。"""

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from runbox.cli.attribution import verify_attribution_outputs
from runbox.domain import ExecutionContext
from runbox.sandbox.executor import RunPythonArgs, SandboxExecutor
from runbox.skills.loader import ROOT
from runbox.workspace.files import digest, safe_path, write_bytes

PATCH = "candidate_patch.yaml"
REPORT = "attribution.md"
BASE = "baseline.yaml"
RUN = "eval_run.jsonl"
SPEC = "eval_spec.md"
OUTPUTS = ("metrics.json", "failure_distribution.csv", "failure_distribution.png", "report.md")
FIXTURES = Path(__file__).resolve().parents[3] / "fixtures/evalops_v1"


@dataclass(frozen=True)
class Evidence:
    """不可变交接包。原始字节与成功生产者标识由宿主持有。"""

    run_id: str
    files: tuple[tuple[str, bytes], ...]
    image_id: str
    script_sha256: str

    def manifest(self, task_id):
        """为当前消费任务派生清单。

        Args:
            task_id: 目标任务身份。
        Returns:
            绑定生产者与输入输出的字典。
        Raises:
            无: 只处理内存字节。
        """
        return dict(task_id=task_id, run_id=self.run_id, status="COMPLETED", image_id=self.image_id,
                    script_sha256=self.script_sha256, sha256={k: digest(v) for k, v in self.files})

    def install(self, context):
        """初始化空工作区，候选初始值严格来自基线。

        Args:
            context: 任务上下文。
        Returns:
            当前任务证据清单。
        Raises:
            ValueError: 工作区已被占用。
        """
        root = context.workspace_root
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            raise ValueError("请使用空工作区")
        for name, raw in self.files:
            write_bytes(root, name, raw)
        write_bytes(root, PATCH, dict(self.files)[BASE])
        return self.manifest(context.task_id)


def produce():
    """在独立目录重建基线统计产物，避免推断历史记录缺失的输入哈希。

    Args:
        无: 使用受信夹具与本地 Docker。
    Returns:
        带生产者身份的冻结证据。
    Raises:
        ValueError: 运行失败或字节清单不一致。
    """
    with TemporaryDirectory(prefix="rb-producer-") as temp:
        root = Path(temp)
        ctx = ExecutionContext(task_id=uuid4().hex, trace_id="producer", workspace_root=root)
        inputs = {k: (FIXTURES / k).read_bytes() for k in (RUN, SPEC)}
        for name, raw in inputs.items():
            write_bytes(root, name, raw)
        script = (ROOT / "badcase_attribution/analyze.py").read_bytes()
        write_bytes(root, "analyze.py", script)
        args = RunPythonArgs(script_path="analyze.py", input_paths=list(inputs), timeout_seconds=45.0)
        result = SandboxExecutor().run_python(args, ctx)
        record = result.data
        if not result.ok or record["status"] != "COMPLETED":
            raise ValueError(f"生产者执行失败：{result.error_code}")
        verified = verify_attribution_outputs(root)
        if (record["input_manifest"] != {k: digest(v) for k, v in inputs.items()}
                or record["script_sha256"] != digest(script)
                or verified["output_relative_path"] != record["output_relative_path"]):
            raise ValueError("生产者快照不一致")
        folder = root / verified["output_relative_path"]
        inputs[BASE] = (FIXTURES / PATCH).read_bytes()
        inputs.update({f"task1/{k}": (folder / k).read_bytes() for k in OUTPUTS})
        return Evidence(record["run_id"], tuple(inputs.items()), record["image_id"], digest(script))


def snapshot(context, manifest):
    """从当前工作区取一次有界字节快照供审计或终验。

    Args:
        context: 任务上下文。
        manifest: 初始化时的冻结清单。
    Returns:
        文件字节和同版摘要。
    Raises:
        ValueError: 跨任务、非成功生产者或证据漂移。
    """
    if manifest["task_id"] != context.task_id or manifest["status"] != "COMPLETED":
        raise ValueError("生产者或任务不匹配")
    files = {}
    for name in (*manifest["sha256"], REPORT, PATCH):
        path = safe_path(context.workspace_root, name)
        if path.stat().st_size > 1048576:
            raise ValueError("交付文件过大")
        files[name] = path.read_bytes()
    hashes = {k: digest(v) for k, v in files.items()}
    if any(hashes[k] != v for k, v in manifest["sha256"].items()):
        raise ValueError("证据漂移")
    if not files[REPORT].decode("utf-8").strip():
        raise ValueError("归因报告为空")
    return files, hashes
