"""受限 Docker 的真实集成测试，运行前须已在本机构建沙箱镜像。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import time
from runbox.sandbox.executor import SandboxExecutor, RunPythonArgs
from tests.harness_support import context


def test_docker_png_without_network_and_readonly_input(tmp_path):
    """核验离线绘图与只读输入。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    source="""from pathlib import Path
import matplotlib.pyplot as plt
try:
    Path('/input/script.py').write_text('bad')
except OSError:
    print('input-readonly')
try:
    Path('/root-write-test').write_text('bad')
except OSError:
    print('root-readonly')
plt.plot([1,2],[2,3])
plt.savefig('/output/chart.png')
"""
    (tmp_path/"script.py").write_text(source,encoding="utf-8")
    result=SandboxExecutor().run_python(RunPythonArgs(script_path="script.py"),context(tmp_path))
    assert result.ok, result.model_dump()
    assert "input-readonly" in result.data["stdout"] and "root-readonly" in result.data["stdout"]
    png=(tmp_path/result.data["output_relative_path"]/"chart.png").read_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png)>100
    assert result.data["image_id"].startswith("sha256:")

def test_docker_labels_limits_timeout_kill_and_no_residual_container(tmp_path):
    """核验资源限额、超时强杀与清理。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    (tmp_path/"script.py").write_text("import time; time.sleep(30)")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(SandboxExecutor().run_python,RunPythonArgs(script_path="script.py",timeout_seconds=5.0),context(tmp_path))
        inspected=None
        for _ in range(60):
            query=subprocess.run(["docker","ps","--filter","label=runbox.managed=true","--format","{{.ID}}"],capture_output=True,text=True)
            for cid in query.stdout.split():
                item=json.loads(subprocess.run(["docker","inspect",cid],capture_output=True,text=True,check=True).stdout)[0]
                inspected=item
                break
            if inspected: break
            time.sleep(0.05)
        result=future.result(timeout=20)
    assert inspected is not None
    config,host=inspected["Config"],inspected["HostConfig"]
    assert config["Labels"]["runbox.run_id"]==result.data["run_id"] and config["User"]=="10001:10001"
    assert host["ReadonlyRootfs"] and host["NetworkMode"]=="none" and host["PidsLimit"]==64
    assert host["Memory"]==256*1024*1024 and "ALL" in host["CapDrop"]
    assert result.error_code=="timeout" and result.data["kill_attempted"]
    check=subprocess.run(["docker","ps","-aq","--filter",f'label=runbox.run_id={result.data["run_id"]}'],capture_output=True,text=True,check=True)
    assert not check.stdout.strip()

def test_docker_output_quota_returns_error(tmp_path):
    """验证输出配额阻断。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    (tmp_path/"script.py").write_text("from pathlib import Path; Path('/output/big').write_bytes(b'x'*200000)")
    result=SandboxExecutor(max_output_bytes=1000).run_python(RunPythonArgs(script_path="script.py"),context(tmp_path))
    assert result.error_code=="output_limit" and result.data["hint"]


def test_docker_oom_is_structured_failure(tmp_path):
    """保留内存压力退出码及日志指针。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    (tmp_path/"script.py").write_text("payload = bytearray(512*1024*1024); print(len(payload))")
    result=SandboxExecutor().run_python(RunPythonArgs(script_path="script.py"),context(tmp_path))
    assert result.error_code=="oom" and result.data["exit_code"]==137
    assert result.data["kill_attempted"] and result.data["log_relative_path"]
