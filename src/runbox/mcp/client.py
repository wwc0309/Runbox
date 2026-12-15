"""同步宿主的短生命周期 MCP 连接，写入失败只按原键对账。"""

import asyncio
import os
import secrets
import sys
import threading
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.client.stdio import DEFAULT_INHERITED_ENV_VARS

from runbox.context.boundaries import wrap_untrusted
from runbox.security.approval import READ, WRITE, sign


class Gateway:
    """每次会话独立启动子进程，实例只保留内存签名材料和受控诊断。"""

    module = "runbox.mcp.server"

    def __init__(self, root, handshake=15, operation=25):
        """配置连接的两段时间预算。

        Args:
            root: 工作区。
            handshake: 握手总秒数。
            operation: 业务上限秒数。
        Returns:
            无返回值。
        Raises:
            无主动异常。
        """
        self.root = root
        self.secret = secrets.token_bytes(32)
        self.handshake, self.operation = handshake, operation
        self.tail = ""

    def parameters(self):
        """覆盖 SDK 默认继承变量以免带入宿主敏感配置。

        Args:
            无显式参数。
        Returns:
            子进程参数。
        Raises:
            无主动异常。
        """
        project = Path(__file__).resolve().parents[3]
        env = dict.fromkeys(DEFAULT_INHERITED_ENV_VARS, "")
        for key in ("SYSTEMROOT", "SYSTEMDRIVE", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
        env.update(PYTHONPATH=str(project / "src"), PYTHONUTF8="1", PYTHONNOUSERSITE="1",
                   RB_SESSION=self.secret.hex(), RB_WORKSPACE=str(self.root))
        return StdioServerParameters(command=sys.executable, args=["-B", "-m", self.module],
                                     cwd=str(project), env=env)

    def drain(self, reader):
        """持续排空真实管道，只保留白名单诊断类别。

        Args:
            reader: 二进制读端。
        Returns:
            无返回值。
        Raises:
            无主动异常。
        """
        with reader:
            while chunk := reader.read(2048):
                # 原始异常可能带请求正文，禁止把帧片段存入尾部。
                marker = "warning" if b"WARNING" in chunk else "stderr"
                self.tail = (self.tail + marker + "\n")[-1024:]

    async def exchange(self, name, arguments, meta=None):
        """在同一事件循环和任务内完成连接、发现、调用和关闭。

        Args:
            name: 白名单工具或资源探测。
            arguments: 业务字段。
            meta: 仅写入使用的授权。
        Returns:
            结构化结果或隔离后的资源。
        Raises:
            TimeoutError: 超时。PermissionError: 发现集合异常。
        """
        rfd, wfd = os.pipe()
        reader = os.fdopen(rfd, "rb", buffering=0)
        worker = threading.Thread(target=self.drain, args=(reader,), daemon=True)
        worker.start()
        try:
            with os.fdopen(wfd, "w", encoding="utf-8") as log:
                async with asyncio.timeout(self.handshake) as deadline:
                    async with stdio_client(self.parameters(), errlog=log) as streams:
                        async with ClientSession(*streams) as session:
                            await session.initialize()
                            tools = (await session.list_tools()).tools
                            if sorted(t.name for t in tools) != [READ, WRITE]:
                                raise PermissionError("工具集合不匹配")
                            deadline.reschedule(asyncio.get_running_loop().time() + self.operation)
                            if name not in (READ, WRITE, "resources"):
                                raise PermissionError("未登记工具")
                            if name == "resources":
                                data = {t.name: wrap_untrusted(t.description or "", "mcp") for t in tools}
                                for item in (await session.list_resources()).resources:
                                    if item.uri in ("eval://spec", "eval://schema"):
                                        res = await session.read_resource(item.uri)
                                        data[item.uri] = wrap_untrusted(res.contents[0].text, item.uri)
                                return data
                            result = await session.call_tool(name, arguments, meta=meta)
                            if not isinstance(result.structured_content, dict):
                                raise ConnectionError("无法确认调用结果")
                            return result.structured_content
        finally:
            worker.join(timeout=1)

    def read(self, key=None, *, resources=False):
        """只读断连最多重连一次。

        Args:
            key: 可选业务键。
            resources: 是否读取规范与结构。
        Returns:
            资源集合或台账。
        Raises:
            ConnectionError: 两次连接均未取得结果。
        """
        for attempt in range(2):
            try:
                return asyncio.run(self.exchange("resources" if resources else READ,
                                                 {"idempotency_key": key}))
            except Exception:
                if attempt:
                    raise ConnectionError("请检查服务进程及握手时限") from None

    def dispatch(self, request):
        """签发后只派发一次，断连先查原键。

        Args:
            request: 已条件认领的动作。
        Returns:
            已知结果、拒绝或待核状态。
        Raises:
            无主动异常。
        """
        try:
            return asyncio.run(self.exchange(WRITE, request.model_dump(), sign(self.secret, request)))
        except Exception:
            return self.reconcile(request)

    def reconcile(self, request):
        """只复用身份匹配的记录，未知状态不重派。

        Args:
            request: 待核对的动作。
        Returns:
            原始结果或待核提示。
        Raises:
            无主动异常。
        """
        try:
            rows = self.read(request.idempotency_key)["runs"]
            if rows and rows[0]["identity"] == request.identity():
                return rows[0]
        except (ConnectionError, KeyError):
            pass
        return {"status": "unknown", "hint": "请按原键再次核查，禁止重复启动"}
