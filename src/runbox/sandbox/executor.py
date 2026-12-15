"""AST 预检、不可变快照与受限执行组成的三层沙箱边界。

主路线采用 Docker；只有宿主显式选择的 subprocess 降级模式缺少
操作系统隔离，Docker 不可用时不得静默降级。私有 .runbox 台账
不允许工作区工具写入；本模块统一管理执行进程的完整生命周期。
"""
import ast
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field
from runbox.domain import ToolResult
from runbox.workspace.files import ToolFailure, digest, safe_path

ALLOWED_IMPORTS = {"json", "csv", "math", "statistics", "collections", "pathlib", "matplotlib", "numpy", "time", "sys", "itertools", "re"}
BLOCKED_CALLS = {"eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals", "vars", "breakpoint", "input"}

class RunPythonArgs(BaseModel):
    """模型可见的执行输入参数；执行模式与镜像由宿主管理。

    Attributes:
        script_path (str): UTF-8 脚本在工作区内的相对路径。
        input_paths (list[str]): 显式声明的只读输入文件清单。
        args (list[str]): 脚本命令行参数快照。
        timeout_seconds (float): 执行超时秒数，上限为 60 秒。
    """
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    script_path: str = Field(min_length=1, description="工作区内已写入的 Python 脚本相对路径；执行前进行 AST 预检并冻结快照")
    input_paths: list[str] = Field(default_factory=list, max_length=32, description="显式只读输入文件的工作区相对路径清单，最多32项；Docker 中复制至 /input")
    args: list[str] = Field(default_factory=list, max_length=32, description="传给脚本的命令行参数，最多32项；与完整执行请求一并绑定快照摘要")
    timeout_seconds: float = Field(default=20.0, gt=0, le=60, description="执行超时秒数，必须大于0且不超过60；超时先终止容器或进程树再回填")

class GetExecutionArgs(BaseModel):
    """查询归属于当前任务的执行记录。

    Attributes:
        run_id (str): 宿主生成的不透明执行标识，不作为文件路径使用。
    """
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$", description="run_python 返回的32位执行标识，只能查询当前工作区与任务的记录")

def preflight(source):
    """在创建执行进程前拦截危险语法与调用。

    Args:
        source (str): 完整脚本内容快照。
    Returns:
        None: 静态检查通过；这不代表已证明代码具有系统级隔离。
    Raises:
        ToolFailure: 脚本语法错误，或包含禁止的模块、调用及双下划线属性访问。
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        raise ToolFailure("ast_blocked", "请修正 Python 语法，再调用 run_python") from None
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
            if node.level or any(alias.name == "*" for alias in node.names):
                raise ToolFailure("ast_blocked", "请从允许的分析库显式导入所需名称，禁止相对导入与通配符导入")
        for name in names:
            if name.split(".")[0] not in ALLOWED_IMPORTS:
                raise ToolFailure("ast_blocked", "请使用 json、csv、pathlib、matplotlib 等允许的分析接口，删除被禁止的模块", blocked_module=name)
        if isinstance(node, ast.Name) and (node.id in BLOCKED_CALLS or node.id.startswith("__")):
            raise ToolFailure("ast_blocked", "请删除动态执行与反射代码，使用显式的数据处理逻辑", blocked_name=node.id)
        if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in {"system", "popen", "fork", "spawn", "kill", "exit"}):
            raise ToolFailure("ast_blocked", "请改用数据分析接口；禁止进程控制与私有属性访问", blocked_attribute=node.attr)

def minimal_env():
    """重建干净的子进程环境，禁止继承宿主凭据。

    Args:
        None: 除可信的 Windows 安装根目录外，不复制宿主环境变量。
    Returns:
        dict[str, str]: 解释器与运行平台所需的最小环境配置。
    Raises:
        None: 不加载任何秘密文件。
    """
    result = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "MPLBACKEND": "Agg"}
    if os.name == "nt":
        result["SystemRoot"] = os.environ.get("SystemRoot", r"C:\Windows")
    return result

def kill_tree(process):
    """终止降级执行的完整进程组或进程树，并回收主进程。

    Args:
        process (Popen): 已使用独立进程组或会话启动的子进程对象。
    Returns:
        None: 主进程已退出，或已按受控流程尝试终止。
    Raises:
        OSError: 宿主终止进程失败，由执行入口进一步归一化。
    """
    if os.name == "nt":
        subprocess.run([str(Path(os.environ.get("SystemRoot", r"C:\Windows"))/"System32/taskkill.exe"),
                        "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=10, env=minimal_env())
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=10)

class SandboxExecutor:
    """任务级执行服务，在本地持久化执行台账。

    Attributes:
        exec_mode (str): docker 主路线，或显式指定的 subprocess 降级模式。
        image (str): 宿主选择的预构建镜像，执行前解析为不可变镜像 ID。
        max_output_bytes (int): 监测的输出总字节上限，超限产物予以拒绝。
        max_output_files (int): 监测的输出文件数量上限。
        cancel_check (Callable | None): 宿主实时取消信号的查询函数。
        poll_seconds (float): 资源监测的轮询间隔秒数。
    """
    def __init__(self, *, exec_mode="docker", image="runbox-sandbox:py311", max_output_bytes=8*1024*1024,
                 max_output_files=100, cancel_check=None, poll_seconds=0.05):
        """绑定宿主执行策略，不在初始化时启动进程。

        Args:
            exec_mode (str): 显式选择的执行后端。
            image (str): 已预构建的 Docker 镜像名称。
            max_output_bytes (int): 输出总字节数上限。
            max_output_files (int): 输出文件数量上限。
            cancel_check (Callable | None): 实时取消状态查询函数。
            poll_seconds (float): 轮询间隔秒数。
        Returns:
            None: 仅保存宿主执行策略。
        Raises:
            ValueError: 执行模式不受支持，或资源限制参数无效。
        """
        if exec_mode not in {"docker", "subprocess"} or min(max_output_bytes, max_output_files, poll_seconds) <= 0:
            raise ValueError("invalid sandbox policy")
        self.exec_mode, self.image = exec_mode, image
        self.max_output_bytes, self.max_output_files = max_output_bytes, max_output_files
        self.cancel_check, self.poll_seconds = cancel_check, poll_seconds

    def _private_root(self, context):
        """解析当前任务中仅供宿主使用的执行台账目录。

        Args:
            context (ExecutionContext): 当前任务的工作区边界。
        Returns:
            Path: 宿主私有的执行记录目录。
        Raises:
            PermissionError: 私有元数据目录为软链接，或解析后越出工作区。
        """
        root = context.workspace_root.resolve(strict=True)
        private = root / ".runbox" / "executions"
        if (root / ".runbox").is_symlink() or private.is_symlink() or not private.resolve().is_relative_to(root):
            raise PermissionError()
        private.mkdir(parents=True, exist_ok=True)
        return private

    def _save(self, directory, record):
        """在子进程启动前后，以原子替换方式持久化执行记录。

        Args:
            directory (Path): 宿主管理的单次执行目录。
            record (dict): 不含宿主秘密或完整环境变量的执行记录。
        Returns:
            None: 原子替换持久化记录。
        Raises:
            OSError: 宿主文件系统持久化失败。
        """
        temporary = directory / f"record.{os.getpid()}.{uuid4().hex[:8]}.tmp"
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        target = directory / "record.json"
        # 原因：Windows 下跨进程并发读取 record.json 时，Path.replace 可能短暂触发 WinError 5 共享冲突，
        # 必须有限重试以免被上层误归类为 path_denied。
        for attempt in range(8):
            try:
                temporary.replace(target)
                return
            except PermissionError:
                if attempt == 7:
                    temporary.unlink(missing_ok=True)
                    raise
                time.sleep(0.01 * (attempt + 1))

    def _output_size(self, output):
        """检查输出文件数、总字节数与不安全链接，不跟随软链接。

        Args:
            output (Path): 本次执行专用的输出挂载目录。
        Returns:
            tuple[int, int]: 输出总字节数与文件数量。
        Raises:
            ToolFailure: 输出包含不安全链接，或超过输出配额。
        """
        total, count = 0, 0
        for path in output.rglob("*"):
            if path.is_symlink():
                raise ToolFailure("output_limit", "输出禁止包含软链接；请直接生成普通文件")
            if path.is_file():
                count += 1
                total += path.stat().st_size
            if total > self.max_output_bytes or count > self.max_output_files:
                raise ToolFailure("output_limit", "请减少输出总字节数与文件数量，再重新运行脚本")
        return total, count

    def run_python(self, args, context, *, action_id=None):
        """先持久化宿主分配的动作映射，再启动沙箱。

        Args:
            args: 受控脚本参数。
            context: 任务归属。
            action_id: 可跨检查点复用的调用标识。
        Returns:
            新回执或已有运行的回执。
        Raises:
            OSError: 回执不可读。
        """
        from .recovery import allocate, update
        if action_id is None:
            return self._run(uuid4().hex, args, context, False)
        try:
            run_id, owner = allocate(context, action_id, self.exec_mode)
        except PermissionError:
            return ToolResult(call_id=action_id, ok=False, error_code="cancelled",
                              error_message="任务已取消，请检查原任务状态")
        if not owner:
            return self.get_execution(GetExecutionArgs(run_id=run_id), context)
        result = self._run(run_id, args, context, True)
        update(context, run_id, result.data["status"], result.data.get("container_id"))
        return result

    def _run(self, run_id, args, context, tracked):
        """执行已冻结的脚本，并归一化全部可恢复的沙箱失败。

        Args:
            run_id: 预先分配的执行标识。
            tracked: 是否启用持久化对账与取消轮询。
            args (RunPythonArgs): 脚本、显式输入清单、命令行参数与超时限制。
            context (ExecutionContext): 任务边界、截止时间与取消状态。
        Returns:
            ToolResult: 执行记录与日志引用；失败时附带可行动的修复提示。
        Raises:
            None: 常见校验、文件 I/O 与执行异常统一转换为工具结果。
        """
        try:
            return self._execute(run_id, args, context, tracked)
        except ToolFailure as error:
            return self._rejection(run_id, context, error.code, error.hint, **error.data)
        except (PermissionError, FileNotFoundError) as error:
            code = "path_denied" if isinstance(error, PermissionError) else "not_found"
            return self._rejection(run_id, context, code, "请先 list_files 核对输入，再使用工作区内安全相对路径")
        except Exception:
            return self._rejection(run_id, context, "sandbox_error", "请检查本机 Docker 状态，并缩小脚本与输入后重试有效请求")

    def _rejection(self, run_id, context, code, hint, **metadata):
        """持久化并返回可恢复的预检拒绝或基础设施失败。

        Args:
            run_id (str): 不透明的单次执行标识。
            context (ExecutionContext): 宿主注入的任务边界。
            code (str): 可公开的受控错误类别。
            hint (str): 建议采取的安全修复动作。
            **metadata (Any): 不含秘密的补充诊断字段。
        Returns:
            ToolResult: 失败结果；存储可用时同时提供可查询的执行台账。
        Raises:
            None: 持久化失败仅返回受控标记，不回显宿主原始路径。
        """
        record = {"run_id":run_id,"task_id":context.task_id,"status":"FAILED","error_code":code,"hint":hint,**metadata}
        try:
            directory = self._private_root(context) / run_id
            directory.mkdir(exist_ok=True)
            old = directory / "record.json"
            if old.exists():
                record = {**json.loads(old.read_text(encoding="utf-8")), **record}
            self._save(directory, record)
        except Exception:
            record["receipt_persisted"] = False
        return ToolResult(call_id="pending", ok=False, error_code=code, error_message=hint, data=record)

    def _execute(self, run_id, args, context, tracked):
        """管理快照创建、进程执行、终止清理与台账回填的完整生命周期。

        Args:
            tracked: 是否启用跨进程取消与实际容器标识登记。
            run_id (str): 宿主生成的执行标识。
            args (RunPythonArgs): 已校验的执行请求。
            context (ExecutionContext): 宿主注入的任务与工作区边界。
        Returns:
            ToolResult: 完成或失败的执行结果及其元数据。
        Raises:
            ToolFailure/OSError: 清理子进程后，由 run_python 统一转换为结构化失败。
        """
        from runbox.runtime.tools import context_error
        from .recovery import stopped, update
        import re
        source_path = safe_path(context.workspace_root, args.script_path)
        if source_path.stat().st_size > 1_048_576:
            raise ToolFailure("file_too_large", "请将脚本控制在1 MiB以内，必要时拆分分析步骤")
        source = source_path.read_bytes()
        preflight(source.decode("utf-8"))
        directory = self._private_root(context) / run_id
        snapshot = directory / "input"
        snapshot.mkdir(parents=True)
        (snapshot / "script.py").write_bytes(source)
        manifest, total = {}, 0
        for relative in args.input_paths:
            path = safe_path(context.workspace_root, relative)
            size = path.stat().st_size
            total += size
            if total > 32*1024*1024 or size > 16*1024*1024:
                raise ToolFailure("file_too_large", "请显式选择较小的输入文件，避免超过单文件与输入总量上限")
            target = snapshot.joinpath(*Path(relative.replace("\\", "/")).parts)
            if target == snapshot / "script.py":
                raise ToolFailure("invalid_arguments", "script.py 是冻结脚本入口的保留名称，请为输入文件选择其他相对路径")
            target.parent.mkdir(parents=True, exist_ok=True)
            raw = path.read_bytes()
            target.write_bytes(raw)
            manifest[relative] = digest(raw)
        output_rel = f"artifacts/sandbox-{run_id}"
        output = safe_path(context.workspace_root, output_rel, exists=False)
        output.mkdir(parents=True)
        image_id = "explicit-subprocess-no-os-isolation"
        if self.exec_mode == "docker":
            probe = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", self.image], capture_output=True, timeout=15)
            if probe.returncode:
                raise ToolFailure("docker_unavailable", "请先通过 docker/sandbox.Dockerfile 构建 runbox-sandbox:py311，再调用 run_python")
            image_id = probe.stdout.decode().strip()
        record = dict(run_id=run_id, task_id=context.task_id, status="RUNNING", exec_mode=self.exec_mode,
                      isolation="restricted_docker" if self.exec_mode == "docker" else "NO OS ISOLATION",
                      script_sha256=digest(source), input_manifest=manifest,
                      input_manifest_hash=digest(json.dumps(manifest, sort_keys=True).encode()),
                      args_hash=digest(json.dumps(args.model_dump(), sort_keys=True, ensure_ascii=False).encode()),
                      image_id=image_id, output_relative_path=output_rel,
                      container_name=f"runbox-{run_id}", labels={"runbox.managed": "true", "runbox.run_id": run_id})
        (directory / "snapshot.json").write_text(json.dumps({**record, "request":args.model_dump()}, sort_keys=True), encoding="utf-8")
        self._save(directory, record)
        if self.exec_mode == "docker":
            cidfile = directory / "container.id"
            command = ["docker", "run", "--rm", "--cidfile", str(cidfile), "--name", record["container_name"], "--network=none", "--read-only",
                       "--cap-drop=ALL", "--pids-limit=64", "--memory=256m", "--cpus=1", "--user=10001:10001",
                       "--label", "runbox.managed=true", "--label", f"runbox.run_id={run_id}",
                       "--mount", f"type=bind,source={snapshot},target=/input,readonly",
                       "--mount", f"type=bind,source={output},target=/output",
                       "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m", image_id, *args.args]
            child_env = minimal_env()
        else:
            command = [sys.executable, "-I", "-B", str(snapshot / "script.py"), *args.args]
            child_env = minimal_env()
            child_env.update(RUNBOX_INPUT=str(snapshot), RUNBOX_OUTPUT=str(output))
        stdout = directory / "stdout.log"
        stderr = directory / "stderr.log"
        process, failure = None, None
        if tracked and stopped(context):
            raise ToolFailure("cancelled", "请核对任务取消状态")
        try:
            with stdout.open("wb") as out, stderr.open("wb") as err:
                process = subprocess.Popen(command, cwd=snapshot, env=child_env, stdout=out, stderr=err,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                    start_new_session=os.name != "nt")
                record["pid"] = process.pid
                self._save(directory, record)
                started = time.monotonic()
                while process.poll() is None:
                    if tracked and self.exec_mode == "docker" and "container_id" not in record and cidfile.exists():
                        cid = cidfile.read_text(encoding="ascii").strip()
                        if re.fullmatch("[0-9a-f]{64}", cid):
                            update(context, run_id, "RUNNING", cid)
                            record["container_id"] = cid
                            self._save(directory, record)
                    blocked = "cancelled" if tracked and stopped(context) else context_error(context)
                    if blocked or (self.cancel_check and self.cancel_check()):
                        failure = blocked or "cancelled"
                        break
                    if time.monotonic() - started > args.timeout_seconds:
                        failure = "timeout"
                        break
                    try:
                        self._output_size(output)
                    except ToolFailure:
                        failure = "output_limit"
                        break
                    if stdout.stat().st_size + stderr.stat().st_size > 1_048_576:
                        failure = "log_limit"
                        break
                    time.sleep(self.poll_seconds)
        finally:
            # 原因：必须先终止执行进程，才能回填超时或取消结果，防止子进程继续写入。
            if process is not None and (failure or process.poll() is None):
                try:
                    if self.exec_mode == "docker":
                        record["kill_attempted"] = True
                        subprocess.run(["docker", "kill", record["container_name"]], capture_output=True, timeout=15)
                finally:
                    kill_tree(process)
                    if self.exec_mode == "docker":
                        subprocess.run(["docker", "rm", "-f", record["container_name"]], capture_output=True, timeout=15)
        if process is None:
            raise ToolFailure("sandbox_error", "本机执行进程未能启动；请检查 Docker 或显式降级环境，再重试")
        try:
            byte_count, file_count = self._output_size(output)
        except ToolFailure:
            failure, byte_count, file_count = "output_limit", None, None
        # 快任务可能在首次轮询前退出，仍从 Docker 的专用文件补记真实标识。
        if self.exec_mode == "docker" and cidfile.exists():
            cid = cidfile.read_text(encoding="ascii").strip()
            if re.fullmatch("[0-9a-f]{64}", cid):
                record["container_id"] = cid
        exit_code = process.returncode
        if not failure and exit_code:
            failure = "oom" if exit_code == 137 else "nonzero_exit"
            if failure == "oom" and self.exec_mode == "docker":
                subprocess.run(["docker", "kill", record["container_name"]], capture_output=True, timeout=15)
                record["kill_attempted"] = True
        # 日志以限长产物形式复制，宿主原始日志也同步截断，避免持续占用磁盘。
        previews = {}
        for name, path in (("stdout", stdout), ("stderr", stderr)):
            with path.open("rb") as stream:
                if path.stat().st_size <= 65536:
                    raw = stream.read(65536)
                else:
                    marker = b"\n... log truncated ...\n"
                    half = (65536 - len(marker)) // 2
                    head = stream.read(half)
                    stream.seek(-half, 2)
                    raw = head + marker + stream.read(half)
            path.write_bytes(raw)
            previews[name] = raw.decode("utf-8", errors="replace")[-4000:]
            safe_path(context.workspace_root, f"artifacts/log-{run_id}-{name}.txt", exists=False).write_bytes(raw)
        if failure == "output_limit":
            for path in output.rglob("*"):
                if path.is_file() or path.is_symlink():
                    path.unlink()
            record["rejected_output_discarded"] = True
        record.update(status="FAILED" if failure else "COMPLETED", exit_code=exit_code,
                      error_code=failure, stdout=previews["stdout"], stderr=previews["stderr"],
                      log_relative_path=f"artifacts/log-{run_id}-stderr.txt",
                      stdout_relative_path=f"artifacts/log-{run_id}-stdout.txt", output_bytes=byte_count,
                      output_files=file_count, hint="请先读取 stderr 与日志指针，再 read_file 获取脚本最新 sha256，使用 apply_patch 修复后重跑" if failure else "请核对已生成产物的路径、内容与数值，再报告完成")
        self._save(directory, record)
        return ToolResult(call_id="pending", ok=not failure, error_code=failure, data=record)

    def get_execution(self, args, context):
        """只读取属于当前工作区与任务身份的执行记录。

        Args:
            args (GetExecutionArgs): 不透明的执行标识参数。
            context (ExecutionContext): 宿主注入的任务边界。
        Returns:
            ToolResult: 已保存的执行记录，保留原有成功或失败分类。
        Raises:
            ToolFailure/OSError: 台账缺失、损坏或不可读取，由注册表归一化。
        """
        path = self._private_root(context) / args.run_id / "record.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("task_id") != context.task_id:
            raise PermissionError()
        return ToolResult(call_id="pending", ok=record.get("status") == "COMPLETED",
                          error_code=record.get("error_code") or (None if record.get("status") == "COMPLETED" else "interrupted"), data=record)
