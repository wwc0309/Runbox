"""独立验收进程，在真实执行边界记录进程号，断点只存在于测试程序。"""

import logging
import os
import sys
import time
from pathlib import Path


def mark(root, point):
    """同步刷盘后才允许强退，避免依赖等待时间猜测窗口。

    Args:
        root: 临时工作区。
        point: 精确的观测点。
    Returns:
        无返回值。
    Raises:
        OSError: 无法记录独立证人。
    """
    with (root / "observer.log").open("a", encoding="ascii") as out:
        out.write(f"{point} {os.getpid()}\n")
        out.flush()
        os.fsync(out.fileno())
    if (root / ("kill-" + point)).exists():
        os._exit(71)


def observe():
    """包装真实服务的事务和执行边界，不替换其计算。

    Args:
        无显式参数。
    Returns:
        无返回值。
    Raises:
        AssertionError: 继承敏感环境或台账写锁未释放。
    """
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, force=True)
    logging.warning("协议接管前的测试日志")
    import warnings
    warnings.warn("独立进程测试警告")
    from runbox.mcp import server
    from runbox.storage.database import transaction
    assert "UNRELATED_SECRET" not in os.environ
    root = Path(os.environ["RB_WORKSPACE"])
    reserve, evaluate, finish = server.reserve, server.evaluate, server.finish

    def reserved(*args):
        """预留提交后注入断连。

        Args:
            args: 原始业务参数。
        Returns:
            真实认领标记。
        Raises:
            PermissionError: 拒绝重放。
        """
        won = reserve(*args)
        if won:
            mark(root, "reserved")
        return won

    def entered(*args):
        """记录配对管线入口而非台账行数。

        Args:
            args: 真实样本和补丁。
        Returns:
            原管线结果。
        Raises:
            TimeoutError: 执行超时。
        """
        with transaction(root, ledger=True, write=True):
            pass
        mark(root, "entry")
        return evaluate(*args)

    def committed(*args):
        """结果提交后且回包前精确强退。

        Args:
            args: 真实指标。
        Returns:
            无返回值。
        Raises:
            RuntimeError: 提交失败。
        """
        finish(*args)
        mark(root, "committed")

    server.reserve, server.evaluate, server.finish = reserved, entered, committed
    mark(root, "server")
    server.main()


def host():
    """启动命令行或真实沙箱，待审回执可见后停留供父进程强杀。

    Args:
        无显式参数。
    Returns:
        无返回值。
    Raises:
        RuntimeError: 沙箱未正常返回。
    """
    from runbox.mcp.client import Gateway
    Gateway.module = "tests.crash_observer"
    if sys.argv[1] == "sandbox":
        from runbox.domain import ExecutionContext
        from runbox.sandbox.executor import RunPythonArgs, SandboxExecutor
        root, task, mode = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
        ctx = ExecutionContext(task_id=task, trace_id=task, workspace_root=root)
        reply = SandboxExecutor(exec_mode=mode).run_python(
            RunPythonArgs(script_path="sleep.py", timeout_seconds=55), ctx, action_id="script")
        print(reply.model_dump_json(), flush=True)
        return
    from runbox.cli.regression import regression_main
    regression_main()
    if os.environ.get("RB_HOLD"):
        time.sleep(60)


if __name__ == "__main__":
    if "RB_SESSION" in os.environ:
        observe()
    else:
        host()
