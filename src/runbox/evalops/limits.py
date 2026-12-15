"""为确定性规则提供可终止的单例执行进程，复用进程以隔离启动开销。"""

from contextlib import contextmanager
from multiprocessing import get_context

from runbox.evalops.pipeline import _CATEGORY_HANDLERS


def worker(channel):
    """仅执行内置纯规则，不持有数据库连接。

    Args:
        channel: 宿主专用双向管道。
    Returns:
        关闭管道后退出。
    Raises:
        KeyError: 样本类别不受支持。
    """
    try:
        with channel:
            channel.send("ready")
            while True:
                case, patch = channel.recv()
                channel.send(_CATEGORY_HANDLERS[case.category](case, patch))
    except EOFError:
        return


@contextmanager
def bounded_rules():
    """复用独立进程，超时后禁止继续使用该进程。

    Args:
        无显式参数。
    Returns:
        按样本执行的受限回调。
    Raises:
        TimeoutError: 启动或单条规则执行超时。
    """
    # Windows 强制使用独立解释器，不能让数据库连接和协议循环随 fork 复制。
    ctx = get_context("spawn")
    host, child = ctx.Pipe()
    process = ctx.Process(target=worker, args=(child,), daemon=True)
    process.start()
    child.close()
    try:
        if not host.poll(10) or host.recv() != "ready":
            raise TimeoutError("规则进程启动超时")

        def execute(case, patch):
            """单次调用最多等待两秒。

            Args:
                case: 可信样本。
                patch: 已验证的规则。
            Returns:
                预测、轨迹、通过标记和错因。
            Raises:
                TimeoutError: 规则无响应。
            """
            host.send((case, patch))
            if not host.poll(2):
                raise TimeoutError("单条规则执行超时")
            return host.recv()

        yield execute
    finally:
        host.close()
        if process.is_alive():
            process.terminate()
        process.join(2)
        if process.is_alive():
            process.kill()
            process.join()
        process.close()
