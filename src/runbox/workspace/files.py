"""由 ToolRegistry 统一调用的有界任务文件工具。

所有路径必须相对工作区，并在 I/O 前解析真实路径。这只是应用层
访问策略，不是操作系统隔离；不可信脚本必须交由 Docker 执行器运行。
"""
import hashlib
import os
from pathlib import Path, PureWindowsPath
import tempfile
from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_WRITE = 1_048_576
MAX_SLICE = 65_536

class ToolFailure(ValueError):
    """可恢复的工具拒绝异常，不保存宿主原始异常正文。

    Attributes:
        code (str): 稳定的结构化错误类别。
        hint (str): 下一步可安全执行的修复动作。
        data (dict): 可选的非秘密恢复元数据。
    """
    def __init__(self, code, hint, **data):
        """构造可供工具执行器归一化的结构化失败。

        Args:
            code (str): 稳定的受控错误类别。
            hint (str): 建议采取的安全修复动作。
            **data (Any): 可公开的安全恢复元数据。
        Returns:
            None: 仅初始化异常字段。
        Raises:
            None: 不执行任何 I/O 操作。
        """
        super().__init__(code)
        self.code, self.hint, self.data = code, hint, data

class FileArgs(BaseModel):
    """严格校验的工作区相对路径参数。

    Attributes:
        path (str): 相对目标路径，实际 I/O 前仍须再次校验访问边界。
    """
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    path: str = Field(min_length=1, max_length=4096, description="工作区内相对路径；禁止绝对路径、父级跳转、私有目录与越界软链接")

class ReadFileArgs(FileArgs):
    """有界的 UTF-8 文件行切片参数。

    Attributes:
        start_line (int): 从 1 开始计数的切片起始行。
        end_line (int | None): 包含在切片内的结束行；单次最多读取 2000 行。
    """
    start_line: int = Field(default=1, ge=1, description="切片起始行，从1计数；大文件应分片读取")
    end_line: int | None = Field(default=None, ge=1, description="包含在内的结束行；不得早于 start_line，单次最多2000行且受字节限额约束")

    @model_validator(mode="after")
    def ordered(self):
        """校验行切片上下界的先后顺序。

        Args:
            None: 使用当前实例已经过字段校验的参数。
        Returns:
            ReadFileArgs: 上下界合法的当前参数实例。
        Raises:
            ValueError: 结束行小于起始行。
        """
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("reversed interval")
        return self

class ListFilesArgs(FileArgs):
    """有深度与条目数限制的目录遍历参数。

    Attributes:
        max_depth (int): 允许遍历的最大目录深度。
        max_entries (int): 最多返回的目录条目数。
    """
    path: str = Field(default=".", description="待列举或检索的工作区相对目录；默认当前工作区根目录")
    max_depth: int = Field(default=2, ge=0, le=6, description="允许递归的最大目录深度，上限6")
    max_entries: int = Field(default=100, ge=1, le=1000, description="最多返回的目录条目数，上限1000")

class SearchFilesArgs(ListFilesArgs):
    """有界文本检索参数；按字面量匹配，不执行正则表达式。

    Attributes:
        pattern (str): 按字面量匹配的检索文本，避免正则回溯攻击。
        max_files (int): 最多扫描的文件数，二进制文件与超限文件也计入。
        max_file_bytes (int): 单文件允许扫描的最大字节数。
        max_hits (int): 最多返回的匹配条数。
    """
    pattern: str = Field(min_length=1, max_length=512, description="按字面量匹配的非空检索文本，不执行正则表达式")
    max_files: int = Field(default=100, ge=1, le=1000, description="最多扫描的文件数；二进制与超限文件也计入")
    max_file_bytes: int = Field(default=262144, ge=1, le=1048576, description="单个文件最多扫描的字节数；更大的文件跳过")
    max_hits: int = Field(default=50, ge=1, le=500, description="最多返回的匹配预览数，上限500")

class WriteFileArgs(FileArgs):
    """UTF-8 文件写入参数。

    Attributes:
        content (str): 完整的新文件内容，写入前须检查字节上限。
    """
    content: str = Field(description="完整 UTF-8 文件内容；写入前检查字节上限，不能用于越界写入")

class ApplyPatchArgs(FileArgs):
    """以完整文件摘要防漂移的精确局部替换参数。

    Attributes:
        expected_sha256 (str): 由 read_file 或 write_file 获得的预期文件摘要。
        old_text (str): 文件中唯一且非空的待替换子串。
        new_text (str): 替换后的新子串。
    """
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$", description="最近 read_file/write_file 返回的完整文件 sha256，防止修改漂移版本")
    old_text: str = Field(min_length=1, description="原文件中唯一且非空的待替换子串；须先 read_file 核对")
    new_text: str = Field(description="替换后的新子串；修改完成后返回新 sha256")

def safe_path(root, relative, *, exists=True):
    """解析并校验相对路径，兼顾 Windows 盘符与路径语法。

    Args:
        root (Path): 宿主管理的工作区根目录。
        relative (str): 来自不可信调用参数的相对路径。
        exists (bool): 是否要求目标在校验时已存在。
    Returns:
        Path: 解析后仍处于允许范围内的真实路径。
    Raises:
        PermissionError: 路径包含绝对位置、父级跳转、备用数据流或解析后越界。
        OSError: 文件系统路径缺失或不可读取。
    """
    win = PureWindowsPath(relative)
    if win.parts and win.parts[0].lower() == ".runbox":
        raise PermissionError()
    if win.drive or win.root or Path(relative).is_absolute() or ".." in win.parts or ":" in relative:
        raise PermissionError()
    root = root.resolve(strict=True)
    target = root.joinpath(*win.parts).resolve(strict=exists)
    # 原因：先解析软链接再检查路径包含关系，不能依赖不安全的字符串前缀比较。
    if not target.is_relative_to(root):
        raise PermissionError()
    resolved_parts = target.relative_to(root).parts
    # 原因：看似普通的软链接别名也不能暴露宿主私有快照或检查点。
    if resolved_parts and resolved_parts[0].lower() == ".runbox":
        raise PermissionError()
    return target

def digest(raw):
    """直接对原始字节计算摘要，不对内容作任何规范化。

    Args:
        raw (bytes): 文件的原始字节内容。
    Returns:
        str: SHA-256 十六进制摘要。
    Raises:
        None: 仅执行摘要计算，不触发文件或网络访问。
    """
    return hashlib.sha256(raw).hexdigest()

def read_file(args, context):
    """读取有界行切片，同时保留原始 LF 或 CRLF 换行。

    Args:
        args (ReadFileArgs): 文件路径与行切片参数。
        context (ExecutionContext): 宿主注入的工作区边界。
    Returns:
        dict: 切片内容、文件总行数及当前内容摘要。
    Raises:
        ToolFailure: 输入不是普通文件，或文件、切片超过限制。
        OSError/UnicodeError: 文件读取或编码异常，由 ToolRegistry 统一归一化。
    """
    target = safe_path(context.workspace_root, args.path)
    if not target.is_file():
        raise ToolFailure("invalid_file", "请先 list_files 选择工作区内的 UTF-8 普通文件")
    if target.stat().st_size > 64 * 1024 * 1024:
        raise ToolFailure("file_too_large", "请导出较小文件再读取；当前扫描上限64 MiB，不能绕过文件限额", total_lines=None)
    raw = target.read_bytes()
    lines = raw.decode("utf-8").splitlines(keepends=True)
    # 越界空片段不能作为审计引文。
    if args.start_line > len(lines):
        raise ToolFailure("invalid_range", "请核对文件总行数再读取非空片段", total_lines=len(lines))
    end = min(args.end_line or len(lines), len(lines), args.start_line + 1999)
    content = "".join(lines[args.start_line - 1:end])
    if len(content.encode("utf-8")) > MAX_SLICE:
        raise ToolFailure("slice_too_large", "请用 start_line/end_line 缩小行切片，再读取剩余内容", total_lines=len(lines))
    return dict(path=args.path, content=content, total_lines=len(lines),
                start_line=args.start_line, end_line=end, sha256=digest(raw))

def _walk(root, directory, depth):
    """逐项产出已获准访问的后代条目，不递归跟随目录软链接。

    Args:
        root (Path): 工作区边界根目录。
        directory (Path): 已通过路径检查的目录。
        depth (int): 剩余可遍历的目录深度。
    Returns:
        Iterator[Path]: 在深度上限内产出的安全目录条目。
    Raises:
        OSError: 目录遍历失败，由注册表统一转换为工具错误。
    """
    for entry in directory.iterdir():
        try:
            resolved = safe_path(root, str(entry.relative_to(root)))
        except (PermissionError, FileNotFoundError, RuntimeError):
            continue
        yield entry
        if depth > 0 and resolved.is_dir() and not entry.is_symlink():
            yield from _walk(root, entry, depth - 1)

def list_files(args, context):
    """列出数量受限且路径安全的目录条目。

    Args:
        args (ListFilesArgs): 起始目录、遍历深度及条目数量限制。
        context (ExecutionContext): 宿主注入的任务与工作区边界。
    Returns:
        dict: 目录条目及是否达到截断上限的标记。
    Raises:
        OSError: 文件系统操作失败，由注册表归一化。
    """
    root = context.workspace_root.resolve(strict=True)
    directory = safe_path(root, args.path)
    entries = []
    for entry in _walk(root, directory, args.max_depth):
        if len(entries) == args.max_entries:
            return dict(entries=entries, truncated=True)
        entries.append(dict(path=entry.relative_to(root).as_posix(), is_dir=entry.is_dir()))
    return dict(entries=entries, truncated=False)

def search_files(args, context):
    """在受限且路径安全的文件中进行字面量检索，跳过二进制内容。

    Args:
        args (SearchFilesArgs): 检索文本及扫描文件数、单文件字节与命中数上限。
        context (ExecutionContext): 宿主注入的工作区边界。
    Returns:
        dict: 命中结果、已扫描文件数及是否达到上限的标记。
    Raises:
        OSError: 文件系统操作失败，由注册表归一化。
    """
    root = context.workspace_root.resolve(strict=True)
    directory = safe_path(root, args.path)
    hits, scanned = [], 0
    for entry in _walk(root, directory, args.max_depth):
        if not entry.is_file():
            continue
        if scanned >= args.max_files:
            break
        scanned += 1
        if entry.stat().st_size > args.max_file_bytes:
            continue
        raw = entry.read_bytes()
        if b"\x00" in raw:
            continue
        try:
            lines = raw.decode("utf-8").splitlines()
        except UnicodeError:
            continue
        for number, line in enumerate(lines, 1):
            if args.pattern in line:
                hits.append(dict(path=entry.relative_to(root).as_posix(), line=number, preview=line[:512]))
                if len(hits) >= args.max_hits:
                    return dict(hits=hits, scanned_files=scanned, truncated=True)
    return dict(hits=hits, scanned_files=scanned, truncated=scanned >= args.max_files)

def write_bytes(root, relative, raw):
    """以原子替换方式将有界字节内容写入工作区普通文件。

    Args:
        root (Path): 宿主注入的工作区根目录。
        relative (str): 工作区内目标文件的相对路径。
        raw (bytes): 待写入的原始字节内容。
    Returns:
        dict: 相对路径、实际写入字节数与内容摘要。
    Raises:
        ToolFailure: 内容超过大小限制，或目标不是普通文件。
        OSError: 宿主文件操作失败，由注册表归一化。
    """
    if len(raw) > MAX_WRITE:
        raise ToolFailure("file_too_large", "请拆分脚本或减少内容，将单次写入控制在1 MiB以内")
    target = safe_path(root, relative, exists=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    target = safe_path(root, relative, exists=False)
    if target.exists() and not target.is_file():
        raise ToolFailure("invalid_file", "请选择工作区内普通文件，不要写入目录或其他特殊文件")
    fd, temporary = tempfile.mkstemp(prefix=".runbox-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        # 原因：原子替换目录项，写入时不得跟随目标软链接。
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return dict(path=relative, bytes_written=len(raw), sha256=digest(raw))

def write_file(args, context):
    """在任务工作区边界内写入 UTF-8 内容。

    Args:
        args (WriteFileArgs): 目标相对路径与完整文件内容。
        context (ExecutionContext): 宿主注入的任务与工作区边界。
    Returns:
        dict: 包含内容摘要的写入回执。
    Raises:
        OSError/ToolFailure: 注册表将失败转换为带可行动提示的工具结果。
    """
    return write_bytes(context.workspace_root, args.path, args.content.encode("utf-8"))

def apply_patch(args, context):
    """仅对预期版本的文件执行唯一子串替换。

    Args:
        args (ApplyPatchArgs): 预期内容摘要与精确子串替换参数。
        context (ExecutionContext): 宿主注入的任务与工作区边界。
    Returns:
        dict: 修改后的写入回执与新内容摘要。
    Raises:
        ToolFailure: 文件摘要漂移、文件超限或待替换子串不唯一。
        OSError/UnicodeError: 文件或编码异常，由注册表统一归一化。
    """
    target = safe_path(context.workspace_root, args.path)
    if target.stat().st_size > MAX_WRITE:
        raise ToolFailure("file_too_large", "请先缩小文件，确认最新 sha256 后再 apply_patch")
    raw = target.read_bytes()
    if digest(raw) != args.expected_sha256:
        raise ToolFailure("hash_mismatch", "请先 read_file 核对最新内容再 apply_patch", current_sha256=digest(raw))
    text = raw.decode("utf-8")
    if text.count(args.old_text) != 1:
        raise ToolFailure("patch_conflict", "请先 read_file 核对内容，选择在文件中恰好出现一次的 old_text")
    return write_bytes(context.workspace_root, args.path, text.replace(args.old_text, args.new_text, 1).encode("utf-8"))
