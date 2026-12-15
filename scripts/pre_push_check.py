"""在本地核查发布候选、索引与完整可达历史，仅输出规则和不可逆的文件定位。"""

import hashlib
import re
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath

LIMIT = 8 * 1024 * 1024
SAFE_PATHS = {
    ".env.example",
    "src/runbox/llm/secrets.py",
    "frontend/.npmrc",
    "frontend/public/runbox.svg",
}
DENY = re.compile(
    r"^(?:\.env.*|\.venv.*|\.runbox|\.ssh|\.aws|\.gnupg|\.netrc|\.npmrc|\.pypirc|"
    r"id_(?:rsa|ed25519|ecdsa).*|.*(?:credentials?|private[_-]?key|secrets?)(?:\..*)?|"
    r".*\.(?:pem|key|pfx|p12|jks|keystore|db|sqlite.*|log(?:\..*)?|har|png|jpe?g|webp|gif|"
    r"bmp|ico|svg|tiff?|snap|snapshot|heic|avif|jpe|tif|bmp|psd|pcap|dump|bak|db3)|.*-(?:wal|shm|journal)|"
    r"(?:raw[_-]?)?logs?|snapshots?|__snapshots__|.*[_-]snapshot\..*)$", re.I)
RULES = {
    "token": r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|AIza)[\w.-]{10,}"
             r"|bearer\s+[\w.+/=-]{16,}|-----BEGIN [\w ]*PRIVATE KEY-----"
             r"|eyJ[\w-]+\.[\w-]+\.[\w-]+)",
    # 原因：仅匹配硬编码字面量或无点号/括号的明文赋值，避免将 config.deepseek_api_key 等代码表达式误报为泄漏。
    "credential": r"""(?ix)["']?(?:api[_-]?key|[\w-]*token|[\w-]*secret|password|authorization|passwd|
                  access[_-]?key|private[_-]?key)["']?\s*[:=]\s*(?:["'](?!synthetic-)[^\s"']{6,}["']
                  |(?!None\b|True\b|False\b)[A-Za-z0-9_+/=-]{12,}(?:\s|$|\#))""",
    "local-path": r"(?i)(?:\b[a-z]:[\\/]+(?!Windows\b|safe/placeholder\.txt\b)|/(?:home|Users)/[^/\s]+/|file:" + r"///|/mnt/[a-z]/Users/)",
    "privacy": r"(?i)(?:[\w.+-]{1,128}@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)\d{17}[\dx](?!\d))",
    "private-state": r"""(?ix)["'](?:provider_state|raw[_-]?request(?:[_-]?body)?|request[_-]?body|
                       reasoning_content|request_payload)["']\s*:\s*(?:\{(?!"provider":"deepseek","model_id":"offline")|\[|"(?!synthetic|opaque)[^"]{8,}")""",
}
PATTERNS = [(name, re.compile(pattern)) for name, pattern in RULES.items()]


def is_safe_path(name, parts):
    """判定已显式登记的合法模板、脱敏模块或前端文档截图路径。

    Args:
        name: POSIX 规范化的仓库相对路径。
        parts: 拆分后的路径段元组。
    Returns:
        bool: 仅免除文件名级 DENY，后续仍须通过文本内容扫描。
    Raises:
        无: 纯路径字符串判断。
    """
    if name in SAFE_PATHS:
        return True
    return len(parts) == 4 and parts[:3] == ("frontend", "docs", "screenshots") and name.lower().endswith(".png")


def git(root, *args):
    """以只读参数运行 Git，禁止替换对象掩盖原始历史。

    Args:
        root: 当前仓库根。
        *args: 固定 Git 操作与对象标识。
    Returns:
        未解码的标准输出。
    Raises:
        CalledProcessError: 命令失败，调用方只报告规则名。
    """
    return subprocess.run(["git", "--no-replace-objects", "--no-optional-locks", *args],
                          cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, check=True, timeout=90).stdout


def location(scope, name):
    """哈希完整相对路径，避免文件名本身带出敏感信息。

    Args:
        scope: 树、索引或提交短标识。
        name: 原始仓库相对路径。
    Returns:
        可由本地路径复算的定位。
    Raises:
        UnicodeError: 文件名编码不受支持。
    """
    return scope + "/" + hashlib.sha256(name.encode()).hexdigest()[:16]


def plain_file(root, parts):
    """逐段拒绝链接与重解析点，避免跟随仓库外目标。

    Args:
        root: 仓库根。
        parts: 已检查的相对路径段。
    Returns:
        有界普通文件字节。
    Raises:
        OSError: 路径不可读、非常规或已变化。
    """
    path = root
    for component in parts:
        path /= component
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise OSError("link")
    if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
        raise OSError("type")
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) != info.st_size or path.lstat().st_mtime_ns != info.st_mtime_ns:
        raise OSError("changed")
    return raw


def scan(root):
    """核查当前可发布工作树、完整索引、所有分支及待推历史。

    Args:
        root: 要求为非裸 Git 仓库顶层。
    Returns:
        仅含规则和脱敏位置的集合，空集表示扫描通过。
    Raises:
        无，读取和 Git 错误一律转为阻断。
    """
    issues, seen = set(), set()

    def inspect(scope, raw_name, oid=None, mode=None):
        """先判路径再取内容，同内容在不同路径仍单独检查。

        Args:
            scope: 来源。
            raw_name: Git 原始路径。
            oid: 可选对象标识。
            mode: Git 文件类型。
        Returns:
            无，追加脱敏发现。
        Raises:
            UnicodeError: 无法解释路径。
        """
        name = raw_name.decode("utf-8")
        label = location(scope, name)
        parts = PurePosixPath(name).parts
        if (not parts or name.startswith("/") or ":" in name or "\\" in name or ".." in parts
                or (not is_safe_path(name, parts) and any(DENY.fullmatch(p.rstrip(" .")) for p in parts))):
            issues.add(("path", label, 0))
            return
        if mode is not None and mode not in (b"100644", b"100755"):
            issues.add(("unsupported-mode", label, 0))
            return
        try:
            if oid:
                if int(git(root, "cat-file", "-s", oid)) > LIMIT:
                    raise ValueError("large")
                raw = git(root, "cat-file", "blob", oid)
            else:
                raw = plain_file(root, parts)
            if is_safe_path(name, parts) and name.lower().endswith(".png"):
                if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) > LIMIT:
                    raise ValueError("invalid-png")
                return
            if b"\0" in raw or len(raw) > LIMIT:
                raise ValueError("binary")
            content = raw.decode("utf-8-sig")
        except (OSError, ValueError, subprocess.SubprocessError):
            issues.add(("unscannable", label, 0))
            return
        scan_text(content, label)

    def scan_text(content, label):
        """核查文本和提交说明，原始内容不进入发现集合。

        Args:
            content: 解码后的可发布文本。
            label: 不可逆定位。
        Returns:
            无，逐行汇总脱敏结果。
        Raises:
            ValueError: 输入不能按行切分。
        """
        for number, line in enumerate(content.splitlines(), 1):
            for rule, pattern in PATTERNS:
                if pattern.search(line):
                    issues.add((rule, label, number))

    try:
        if git(root, "rev-parse", "--show-toplevel").decode().strip() != root.resolve().as_posix():
            raise ValueError("root")
        if git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
            raise ValueError("shallow")
        # 已正确被 .gitignore 忽略且未跟踪的本地目录（如 .venv/、.runbox/）不会随 Git 提交推送，
        # 仅检查未忽略工作树、索引、已跟踪但被忽略对象及完整历史。
        ignored = git(root, "ls-files", "-z", "-ci", "--exclude-standard")
        for name in ignored.split(b"\0"):
            if name:
                issues.add(("tracked-ignored", location("index", name.decode()), 0))
        # 已删除的工作树文件仍由索引和历史检查，不跟随未跟踪的符号链接。
        deleted = set(git(root, "ls-files", "-z", "-d").split(b"\0"))
        work = git(root, "ls-files", "-z", "-co", "--exclude-standard")
        for name in set(work.split(b"\0")) - deleted - {b""}:
            inspect("work", name)
        for entry in git(root, "ls-files", "-z", "--stage").split(b"\0"):
            if entry:
                header, name = entry.split(b"\t", 1)
                mode, oid, stage = header.split()
                if stage != b"0":
                    issues.add(("unmerged", location("index", name.decode()), 0))
                inspect("index", name, oid.decode(), mode)
        # 按每个提交的完整树枚举，避免增量差分遗漏合并提交、改名和先加入后删除的对象。
        commits = git(root, "rev-list", "--all", "--reflog").splitlines()
        checked_blobs = set()
        for commit in commits:
            rev = commit.decode()
            message = git(root, "cat-file", "commit", rev).partition(b"\n\n")[2]
            scan_text(message.decode(), "commit-" + rev[:12])
            for entry in git(root, "ls-tree", "-rz", rev).split(b"\0"):
                if not entry:
                    continue
                header, name = entry.split(b"\t", 1)
                mode, kind, oid = header.split()
                if kind == b"blob":
                    checked_blobs.add(oid)
                key = (name, mode, oid)
                if key not in seen:
                    seen.add(key)
                    inspect("history-" + rev[:12], name, oid.decode(), mode)
        # 标签可直接指向树或独立对象；无法溯源到已查路径的对象保守阻断。
        objects = git(root, "rev-list", "--objects", "--all", "--reflog", "--no-object-names")
        for oid in set(objects.splitlines()) - checked_blobs - set(commits):
            rev = oid.decode()
            kind = git(root, "cat-file", "-t", rev).strip()
            if kind == b"tag":
                message = git(root, "cat-file", "tag", rev).partition(b"\n\n")[2]
                scan_text(message.decode(), "tag-" + rev[:12])
            elif kind != b"tree":
                issues.add(("unmapped-object", "object-" + rev[:12], 0))
    except Exception:
        issues.add(("scan-incomplete", "repository", 0))
    return issues


def main():
    """输出有限的脱敏定位，绝不推送或改动索引。

    Args:
        无，在当前仓库根执行。
    Returns:
        有阻断返回一，否则返回零。
    Raises:
        OSError: 无法输出诊断。
    """
    findings = scan(Path.cwd())
    for rule, label, line in sorted(findings):
        print(rule, label, line)
    print("BLOCK" if findings else "PASS", len(findings))
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
