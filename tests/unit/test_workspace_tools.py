"""工作区访问边界与可行动错误提示的契约测试。"""
import hashlib
import json
from pathlib import Path
import pytest
from runbox.llm import ToolCall
from runbox.runtime.tools import workspace_sandbox_registry
from runbox.workspace.files import ReadFileArgs, read_file
from tests.harness_support import context


def invoke(root, name, **args):
    """在指定根内调用工作区工具。

    Args:
        root: 独立工作区。
        name: 工具名称。
        args: 工具参数。
    Returns:
        工具回执。
    Raises:
        ValueError: 输入不符合协议。
    """
    return workspace_sandbox_registry().execute(ToolCall(id="c", name=name, arguments=args, raw_arguments=""), context(root))

def test_five_tools_and_hash_repair(tmp_path):
    """验证五种文件操作与摘要修补。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    written = invoke(tmp_path, "write_file", path="nested/a.txt", content="first\r\nsecond\r\n")
    assert written.ok and written.data["bytes_written"] == 15
    read = invoke(tmp_path, "read_file", path="nested/a.txt", start_line=2, end_line=2)
    assert read.data["content"] == "second\r\n"
    assert invoke(tmp_path,"list_files").data["entries"]
    assert len(invoke(tmp_path,"search_files",pattern="second").data["hits"]) == 1
    stale = invoke(tmp_path,"apply_patch",path="nested/a.txt",expected_sha256="0"*64,old_text="second",new_text="third")
    assert stale.error_code == "hash_mismatch" and stale.data["current_sha256"] == written.data["sha256"]
    assert "read_file" in stale.data["hint"]
    fixed = invoke(tmp_path,"apply_patch",path="nested/a.txt",expected_sha256=stale.data["current_sha256"],old_text="second",new_text="third")
    assert fixed.ok and fixed.data["sha256"] != written.data["sha256"]

@pytest.mark.parametrize("path",["../outside","C:/Windows/win.ini","/etc/passwd",r"\\host\share",r"..\escape","a:stream",".runbox/x"])
@pytest.mark.parametrize("name,extra",[("read_file",{}),("write_file",{"content":"bad"}),("list_files",{}),("search_files",{"pattern":"x"})])
def test_path_rejections(tmp_path,path,name,extra):
    """核验危险路径被拒绝。

    Args:
        tmp_path: 独立临时目录。
        path: 待验证路径。
        name: 工具名称。
        extra: 附加操作参数。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    result = invoke(tmp_path,name,path=path,**extra)
    assert result.error_code == "path_denied" and "hint" in result.error_message

@pytest.mark.parametrize("name,extra",[("read_file",{}),("write_file",{"content":"bad"}),("list_files",{}),("search_files",{"pattern":"x"})])
def test_symlink_escape(tmp_path,name,extra):
    """核查链接逃逸防线。

    Args:
        tmp_path: 独立临时目录。
        name: 工具名称。
        extra: 附加操作参数。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    workspace=tmp_path/"ws"; workspace.mkdir()
    outside=tmp_path/"outside"; outside.mkdir()
    (outside/"a").write_text("secret")
    (workspace/"link").symlink_to(outside,target_is_directory=True)
    path="link/a" if name in ("read_file","write_file") else "link"
    assert invoke(workspace,name,path=path,**extra).error_code == "path_denied"
    assert not invoke(workspace,"list_files").data["entries"]
    assert not invoke(workspace,"search_files",pattern="secret").data["hits"]

def test_large_file_slices_and_bounds(tmp_path):
    """核对大文件分片边界。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    (tmp_path/"large.txt").write_bytes(b"abc\r\n"*300000)
    data=invoke(tmp_path,"read_file",path="large.txt",start_line=250001,end_line=250002).data
    assert data["content"]=="abc\r\nabc\r\n" and data["total_lines"]==300000
    (tmp_path/"long.txt").write_bytes(b"x"*70000)
    result=invoke(tmp_path,"read_file",path="long.txt")
    assert result.error_code=="slice_too_large" and result.data["total_lines"]==1
    assert "start_line" in result.data["hint"]

def test_io_validation_and_scan_caps(tmp_path,monkeypatch):
    """验证扫描上限与异常脱敏。

    Args:
        tmp_path: 独立临时目录。
        monkeypatch: 测试期替换夹具。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    assert invoke(tmp_path,"read_file",path="missing").error_code=="not_found"
    assert invoke(tmp_path,"read_file",path="missing",start_line=0).error_code=="invalid_arguments"
    (tmp_path/"a").write_bytes(b"\x00binary")
    (tmp_path/"b").write_text("needle\nneedle\n")
    assert not invoke(tmp_path,"search_files",pattern="needle",max_files=1).data["hits"]
    assert len(invoke(tmp_path,"search_files",pattern="needle",max_hits=1).data["hits"])==1
    assert len(invoke(tmp_path,"list_files",max_entries=1).data["entries"])==1
    def broken(*args,**kwargs):
        """模拟宿主读取故障。

        Args:
            args: 工具参数。
            kwargs: 调用选项。
        Returns:
            无。
        Raises:
            OSError: 注入的宿主错误。
        """
        raise OSError("synthetic host error")
    monkeypatch.setattr(Path,"read_bytes",broken)
    result=invoke(tmp_path,"read_file",path="b")
    assert not result.ok and "hint" in result.error_message and "synthetic host" not in result.error_message


def test_internal_link_cannot_read_or_modify_private_snapshots(tmp_path):
    """验证链接不能访问内部快照。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    private=tmp_path/".runbox"; private.mkdir()
    (private/"snapshot.txt").write_text("immutable")
    (tmp_path/"alias").symlink_to(private,target_is_directory=True)
    assert invoke(tmp_path,"read_file",path="alias/snapshot.txt").error_code=="path_denied"
    assert invoke(tmp_path,"write_file",path="alias/snapshot.txt",content="changed").error_code=="path_denied"
    assert (private/"snapshot.txt").read_text()=="immutable"
