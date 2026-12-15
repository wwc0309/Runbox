"""AST 预检、不可变快照、有界降级执行与失败归一化测试。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest
from runbox.sandbox.executor import SandboxExecutor, RunPythonArgs, GetExecutionArgs, preflight, minimal_env, kill_tree
from runbox.workspace.files import ToolFailure
from tests.harness_support import context

@pytest.mark.parametrize("source",["import subprocess","import socket","import ctypes","import multiprocessing",
    "import os; os.system('x')","eval('1')","exec('1')","__import__('os')","import pathlib; pathlib.Path.__class__",
    "from pathlib import *","compile('x','x','exec')"])
def test_ast_blocks_dangerous_code(source):
    """核验静态预检拒绝危险脚本。

    Args:
        source: 待检查脚本。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    with pytest.raises(ToolFailure,match="ast_blocked"):
        preflight(source)

@pytest.mark.parametrize("source",["import csv, json; print(json.dumps({'x':1}))", "from pathlib import Path; print(Path('a'))", "import matplotlib.pyplot as plt; plt.plot([1,2])"])
def test_ast_allows_analysis(source):
    """验证合法分析脚本获准。

    Args:
        source: 待检查脚本。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    preflight(source)

def run(root,source,**kwargs):
    """在独立子进程执行显式脚本。

    Args:
        root: 独立工作区。
        source: 待检查脚本。
        kwargs: 调用选项。
    Returns:
        执行回执。
    Raises:
        ValueError: 输入不符合协议。
    """
    (root/"script.py").write_text(source,encoding="utf-8")
    return SandboxExecutor(exec_mode="subprocess",**kwargs).run_python(RunPythonArgs(script_path="script.py",timeout_seconds=3.0),context(root))

def test_snapshot_digests_survive_source_change(tmp_path):
    """核对源文件变更不影响执行快照。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    (tmp_path/"data.txt").write_text("original",encoding="utf-8")
    (tmp_path/"script.py").write_text("print('ok')",encoding="utf-8")
    service=SandboxExecutor(exec_mode="subprocess")
    result=service.run_python(RunPythonArgs(script_path="script.py",input_paths=["data.txt"],args=["one"]),context(tmp_path))
    assert result.ok and result.data["isolation"]=="NO OS ISOLATION"
    (tmp_path/"data.txt").write_text("changed")
    (tmp_path/"script.py").write_text("print('changed')")
    snap=tmp_path/".runbox/executions"/result.data["run_id"]
    assert (snap/"input/data.txt").read_text()=="original" and (snap/"input/script.py").read_text()=="print('ok')"
    frozen=json.loads((snap/"snapshot.json").read_text())
    assert frozen["script_sha256"]==result.data["script_sha256"] and frozen["args_hash"] and frozen["input_manifest_hash"]
    assert service.get_execution(GetExecutionArgs(run_id=result.data["run_id"]),context(tmp_path)).ok

def test_zero_inherited_environment_real_child(tmp_path,monkeypatch):
    """核查真实子进程环境隔离。

    Args:
        tmp_path: 独立临时目录。
        monkeypatch: 测试期替换夹具。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    monkeypatch.setenv("RUNBOX_SYNTHETIC_HOST_CANARY","must-not-inherit")
    env=minimal_env()
    child=subprocess.run([sys.executable,"-I","-c","import os,json; print(json.dumps(dict(os.environ)))"],env=env,capture_output=True,text=True,check=True)
    assert "RUNBOX_SYNTHETIC_HOST_CANARY" not in child.stdout and "must-not-inherit" not in child.stdout
    assert not any("KEY" in k or "SECRET" in k for k in env)

def test_fallback_error_timeout_output_limit_and_cancel(tmp_path):
    """验证退出、超时、限额与取消回执。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    failed=run(tmp_path,"raise ValueError('repair me')")
    assert failed.error_code=="nonzero_exit" and "repair me" in failed.data["stderr"] and failed.data["log_relative_path"]
    (tmp_path/"script.py").write_text("import time; time.sleep(10)")
    timeout=SandboxExecutor(exec_mode="subprocess").run_python(RunPythonArgs(script_path="script.py",timeout_seconds=0.2),context(tmp_path))
    assert timeout.error_code=="timeout"
    cancelled=SandboxExecutor(exec_mode="subprocess",cancel_check=lambda:True).run_python(RunPythonArgs(script_path="script.py"),context(tmp_path))
    assert cancelled.error_code=="cancelled"
    service=SandboxExecutor(exec_mode="subprocess",max_output_bytes=10)
    output=tmp_path/"output"; output.mkdir(); (output/"big").write_bytes(b"x"*11)
    with pytest.raises(ToolFailure): service._output_size(output)
    (output/"big").unlink()
    for i in range(3): (output/str(i)).write_text("x")
    with pytest.raises(ToolFailure): SandboxExecutor(max_output_files=2)._output_size(output)

def test_all_sandbox_failures_are_results(tmp_path):
    """验证各类沙箱故障均返回结构化结果。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    blocked=run(tmp_path,"import socket")
    assert blocked.error_code=="ast_blocked" and blocked.data["hint"]
    missing=SandboxExecutor().run_python(RunPythonArgs(script_path="no.py"),context(tmp_path))
    assert missing.error_code=="not_found"
    assert not SandboxExecutor(image="runbox-deliberately-missing:offline").run_python(RunPythonArgs(script_path="script.py"),context(tmp_path)).ok

@pytest.mark.skipif(os.name!="nt",reason="Windows-specific process tree contract")
def test_windows_taskkill_tree_uses_group_flags(tmp_path,monkeypatch):
    """核对进程树清理参数。

    Args:
        tmp_path: 独立临时目录。
        monkeypatch: 测试期替换夹具。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    import runbox.sandbox.executor as module
    calls=[]
    real_run=module.subprocess.run
    def capture(cmd,**kwargs):
        """记录并转发进程命令。

        Args:
            cmd: 实际子进程命令。
            kwargs: 调用选项。
        Returns:
            真实子进程结果。
        Raises:
            OSError: 进程启动失败。
        """
        calls.append(cmd)
        return real_run(cmd,**kwargs)
    monkeypatch.setattr(module.subprocess,"run",capture)
    result=run(tmp_path,"import time; time.sleep(10)",cancel_check=lambda:True)
    assert result.error_code=="cancelled" and any('/F' in c and '/T' in c and '/PID' in c for c in calls)


@pytest.mark.skipif(os.name!="nt",reason="Windows-specific descendant cleanup")
def test_real_windows_grandchild_tree_is_killed(tmp_path):
    """确认孙进程随宿主清理。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    import ctypes
    import time
    pid_file=tmp_path/"grandchild.pid"
    code="import subprocess,sys,time; from pathlib import Path; child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(60)"
    parent=subprocess.Popen([sys.executable,"-I","-c",code,str(pid_file)],env=minimal_env(),creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        grandchild = None
        for _ in range(250):
            if pid_file.exists():
                text = pid_file.read_text().strip()
                if text.isdigit():
                    grandchild = int(text)
                    break
            time.sleep(0.02)
        assert grandchild is not None, "trusted test child did not publish a complete PID"
        kill_tree(parent)
        kernel=ctypes.windll.kernel32
        kernel.OpenProcess.argtypes=[ctypes.c_ulong,ctypes.c_int,ctypes.c_ulong]
        kernel.OpenProcess.restype=ctypes.c_void_p
        kernel.GetExitCodeProcess.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_ulong)]
        kernel.CloseHandle.argtypes=[ctypes.c_void_p]
        handle=kernel.OpenProcess(0x1000,False,grandchild)
        if handle:
            value=ctypes.c_ulong()
            assert kernel.GetExitCodeProcess(handle,ctypes.byref(value))
            kernel.CloseHandle(handle)
            assert value.value != 259
        assert parent.poll() is not None
    finally:
        if parent.poll() is None: kill_tree(parent)


def test_ast_rejection_receipt_can_be_queried(tmp_path):
    """核对静态拒绝后的查询回执。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    (tmp_path/"script.py").write_text("import socket")
    service=SandboxExecutor(exec_mode="subprocess")
    result=service.run_python(RunPythonArgs(script_path="script.py"),context(tmp_path))
    restored=service.get_execution(GetExecutionArgs(run_id=result.data["run_id"]),context(tmp_path))
    assert restored.error_code=="ast_blocked" and restored.data["status"]=="FAILED"
