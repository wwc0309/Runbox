"""仅在独立临时仓库构造发布风险，不接触本机秘密或远端。"""

import subprocess
import sys
from pathlib import Path

from scripts.pre_push_check import scan


def git(root, *args):
    """用虚构身份在临时仓库运行不带签名和钩子的 Git。

    Args:
        root: 测试目录。
        *args: 测试操作。
    Returns:
        无，失败中止。
    Raises:
        CalledProcessError: Git 操作失败。
    """
    author_email = "fixture" + "@example.invalid"
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", f"user.email={author_email}",
                    "-c", "commit.gpgSign=false", "-c", "core.hooksPath=disabled-hooks", *args],
                   cwd=root, capture_output=True, check=True)


def test_deleted_history(tmp_path):
    """工作树清理之后仍需报告旧对象，诊断不得包含文件名或内容。

    Args:
        tmp_path: 空仓库。
    Returns:
        无，核验进程退出码和脱敏位置。
    Raises:
        AssertionError: 历史漏检或信息泄露。
    """
    git(tmp_path, "init")
    assert scan(tmp_path) == set()
    token = "sk-" + "synthetic" * 4
    filename = "fixture-sensitive.txt"
    (tmp_path / filename).write_text("ok\n" + token)
    (tmp_path / ".env.local").write_text("fake")
    git(tmp_path, "add", "-f", filename, ".env.local")
    git(tmp_path, "commit", "-m", "synthetic fixture")
    git(tmp_path, "rm", "--", filename, ".env.local")
    git(tmp_path, "commit", "-m", "remove fixture")
    script = Path(__file__).resolve().parents[2] / "scripts/pre_push_check.py"
    result = subprocess.run([sys.executable, str(script)], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1 and "token history-" in result.stdout and "path history-" in result.stdout
    assert " 2\n" in result.stdout and not result.stderr
    assert all(value not in result.stdout for value in (filename, token, ".env.local", str(tmp_path)))


def test_index_ignored_and_unreadable(tmp_path):
    """区分暂存快照、忽略后仍跟踪的文件和不可解码的候选。

    Args:
        tmp_path: 非仓库目录，随后初始化。
    Returns:
        无，逐类检查阻断。
    Raises:
        AssertionError: 无法扫描时放行。
    """
    assert scan(tmp_path)
    git(tmp_path, "init")
    path = tmp_path / "example.txt"
    path.write_text("api_key = " + "synthetic" * 3)
    git(tmp_path, "add", path.name)
    path.write_text("public")
    (tmp_path / ".gitignore").write_text(path.name)
    (tmp_path / "opaque").write_bytes(b"\xff\x00")
    payload = '{"provider_' + 'state": {}}\n' + "user" + "@example.invalid\n" + "C:" + "/Users/fake"
    (tmp_path / "report").write_text(payload)
    findings = scan(tmp_path)
    assert any(rule == "credential" and where.startswith("index/") for rule, where, _ in findings)
    assert {"tracked-ignored", "unscannable", "privacy", "private-state", "local-path"} <= {
        row[0] for row in findings}


def test_clean_repo_and_ignored_venv_not_blocked(tmp_path):
    """正常源码表达式与被 .gitignore 忽略的本地 .venv 目录不应触发误报。

    Args:
        tmp_path: 临时 Git 仓库。
    Returns:
        无，核验自检通过。
    Raises:
        AssertionError: 存在误报阻断。
    """
    git(tmp_path, "init")
    (tmp_path / ".gitignore").write_text(".venv/\n.runbox/\n", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "python.exe").write_bytes(b"fake-bin")
    (tmp_path / ".env.example").write_text("DEEPSEEK_API_KEY=\nRUNBOX_HMAC_SECRET=\n", encoding="utf-8")
    (tmp_path / "src" / "runbox" / "llm").mkdir(parents=True)
    (tmp_path / "src" / "runbox" / "llm" / "secrets.py").write_text(
        'api_key = config.deepseek_api_key\nmessages = []\nsystem_root = r"C:' + '\\Windows"\n',
        encoding="utf-8",
    )
    git(tmp_path, "add", ".gitignore", ".env.example", "src/runbox/llm/secrets.py")
    git(tmp_path, "commit", "-m", "clean baseline")
    assert scan(tmp_path) == set()
