"""FastAPI 单实例入口，所有同步读写均在线程中完成。"""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.exceptions import HTTPException

from runbox.server import views
from runbox.server.sse import Bus, frames, validate_cursor
from runbox.server.worker import Offline, Worker
from runbox.storage.events import Fault, Store, clean, row, snapshot, summary, uid
from runbox.storage.turns import approve, get_card, send, start
from runbox.trace.collector import spans
from runbox.web.static import mount


class Input(BaseModel):
    """拒绝隐含授权字段及凭证样式的输入。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True, str_max_length=4000)

    @field_validator("*")
    @classmethod
    def safe(cls, value):
        """校验公开文本，防止错误响应回显私密输入。

        Args:
            cls: 传入的 cls 参数。
            value: 待处理的值。
        Returns:
            已核准字段。
        Raises:
            ValueError: 文本为空或疑似秘密。
        """
        if isinstance(value, str) and (not value or clean(value) != value):
            raise ValueError("无效文本")
        return value


class Config(Input):
    """客户端展示配置，实际执行始终使用离线适配器和受限 Docker。"""

    model: str = "offline"
    thinking: bool = False
    max_calls: int = Field(default=30, ge=1, le=1000)
    deadline: int = Field(default=300, ge=1, le=86400)
    sandbox: str = "restricted_docker"


class Run(Input):
    """冻结单轮任务类型和预算。"""

    task_kind: Literal["attribution", "audit_revision", "regression"]
    goal: str
    dataset: Literal["evalops_v1"] = "evalops_v1"
    config: Config = Field(default_factory=Config)


class Session(Input):
    """允许仅创建会话，也允许同时提交首条消息。"""

    dataset: Literal["evalops_v1"] = "evalops_v1"
    title: str | None = None
    content: str | None = None
    client_msg_id: str | None = None


class Message(Input):
    """普通会话输入不具备审批权限。"""

    content: str
    client_msg_id: str
    mode: Literal["follow_up", "clarification_reply", "queue_steering"]
    target_run_id: str | None = None


class Decision(Input):
    """正式审批必须完整提交用户看到的绑定字段。"""

    decision: Literal["approve", "reject"]
    approval_version: int
    canonical_args_sha256: str
    idempotency_key: str
    reason: str | None = None


def create_app(workspace, *, workers=4, model=Offline, dist=None):
    """装配路由、持久化仓库与受限工作池。

    Args:
        workspace: 宿主目录。
        workers: 传入的 workers 参数。
        model: 离线模型。
        dist: 构建产物目录。
    Returns:
        工作台应用。
    Raises:
        OSError: 数据目录不可用。
    """
    bus = Bus()
    store = Store(Path(workspace), bus.notify)
    worker = Worker(store, model, workers)

    @asynccontextmanager
    async def lifespan(app):
        """在服务启动前完成对账，停机时停止订阅并收回工作线程。

        Args:
            app: FastAPI。
        Returns:
            服务运行区间。
        Raises:
            无主动异常。
        """
        await asyncio.to_thread(worker.start)
        try:
            yield
        finally:
            bus.close()
            await asyncio.to_thread(worker.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.worker, app.state.store, app.state.bus = worker, store, bus

    @app.exception_handler(HTTPException)
    @app.exception_handler(RequestValidationError)
    @app.exception_handler(Fault)
    @app.exception_handler(Exception)
    async def failure(request, error):
        """将不同来源的异常压缩成统一的可恢复错误。

        Args:
            request: 请求对象。
            error: 受控错误码。
        Returns:
            不含内部细节的 JSON。
        Raises:
            无主动异常。
        """
        if isinstance(error, RequestValidationError):
            error = Fault(400, "请求字段无效", "请核对输入、类型与范围")
        if isinstance(error, HTTPException):
            error = Fault(error.status_code, "请求方法或地址错误", "请核对接口")
        if not isinstance(error, Fault):
            error = Fault(500, "服务处理失败", "请重新查询状态")
        return JSONResponse(error.body, status_code=error.status)

    @app.get("/api/health")
    def health():
        """提供不依赖图线程的健康检查。

        Args:
            无。
        Returns:
            服务状态。
        Raises:
            无主动异常。
        """
        return {"status": "ok"}

    @app.get("/api/sessions")
    def sessions(search: str = "", status: str = "", limit: int = 100):
        """按标题和调度状态检索历史会话。

        Args:
            search: 标题关键词。
            status: 目标状态。
            limit: 最大行数。
        Returns:
            会话摘要列表。
        Raises:
            无主动异常。
        """
        with store.open() as db:
            return [summary(x) for x in db.execute("""SELECT * FROM sessions WHERE instr(lower(title),lower(?))
                    AND (?='' OR status=?) ORDER BY updated_at DESC,rowid DESC LIMIT ?""",
                    (search, status, status, max(0, min(limit, 500))))]

    @app.post("/api/sessions")
    def create(body: Session):
        """原子创建会话和可选的首轮。

        Args:
            body: 请求体。
        Returns:
            会话与可选运行标识。
        Raises:
            无主动异常。
        """
        with store.open(True) as db:
            result, sid = send(db, None, body.client_msg_id or uid(), body.content or "", title=body.title)
        worker.wake.set()
        return dict(session_id=sid, **({"run_id": result["run_id"]} if result else {}))

    @app.post("/api/sessions/{session_id}/messages")
    def submit(session_id: str, body: Message):
        """去重后投递消息，异步触发必要的认领。

        Args:
            session_id: 会话编号。
            body: 请求体。
        Returns:
            消息回执。
        Raises:
            Fault: 状态不允许。
        """
        with store.open(True) as db:
            result, _ = send(db, session_id, body.client_msg_id, body.content, body.mode, body.target_run_id)
        worker.wake.set()
        return result

    @app.get("/api/sessions/{session_id}")
    def session_view(session_id: str):
        """读取包含轮次的会话快照。

        Args:
            session_id: 会话编号。
        Returns:
            会话快照。
        Raises:
            Fault: 会话不存在。
        """
        with store.open() as db:
            return snapshot(db, session_id, True)

    @app.get("/api/runs")
    def runs(status: str = "", kind: str = "", limit: int = 100, cursor: str = ""):
        """按最新创建顺序分页，游标使用上页末项的运行标识。

        Args:
            status: 目标状态。
            kind: 业务类型。
            limit: 最大行数。
            cursor: 已确认的事件序号。
        Returns:
            运行摘要列表。
        Raises:
            无主动异常。
        """
        with store.open() as db:
            return [summary(x) for x in db.execute("""SELECT * FROM runs WHERE (?='' OR status=?)
                AND (?='' OR task_kind=?) AND (?='' OR rowid<(SELECT rowid FROM runs WHERE run_id=?))
                ORDER BY rowid DESC LIMIT ?""", (status, status, kind, kind, cursor, cursor, max(0, min(500, limit))))]

    @app.post("/api/runs")
    def create_run(body: Run):
        """排队创建独立执行。

        Args:
            body: 请求体。
        Returns:
            新运行标识。
        Raises:
            无主动异常。
        """
        with store.open(True) as db:
            rid, _ = start(db, body.goal, body.task_kind, body.config.model_dump())
        worker.wake.set()
        return {"run_id": rid}

    @app.get("/api/runs/{run_id}")
    def run_view(run_id: str):
        """获取运行与已提交事件。

        Args:
            run_id: 运行编号。
        Returns:
            运行快照。
        Raises:
            Fault: 运行不存在。
        """
        with store.open() as db:
            return snapshot(db, run_id)

    @app.post("/api/runs/{run_id}/retry")
    def retry(run_id: str):
        """复用冻结配置，重新生成执行身份，不沿用任何批准。

        Args:
            run_id: 运行编号。
        Returns:
            新运行标识。
        Raises:
            无主动异常。
        """
        with store.open() as db:
            data = summary(row(db, run_id))
        return create_run(Run(**{k: data[k] for k in Run.model_fields}))

    @app.post("/api/runs/{run_id}/cancel")
    def stop(run_id: str):
        """冻结尚未派发的任务并触发执行器取消。

        Args:
            run_id: 运行编号。
        Returns:
            空响应。
        Raises:
            无主动异常。
        """
        worker.cancel(run_id)
        return Response(status_code=204)

    def stream(request, key, session, after_seq):
        """优先校验浏览器重连游标，返回响应头前完成资源校验。

        Args:
            request: 请求对象。
            key: 资源标识。
            session: 会话投影或会话流标记。
            after_seq: 查询游标。
        Returns:
            断点流。
        Raises:
            Fault: 游标非法或资源不存在。
        """
        with store.open() as db:
            row(db, key, session)
        raw = request.headers.get("last-event-id", after_seq)
        if not re.fullmatch("[0-9]{1,18}", raw):
            raise Fault(400, "非法事件游标", "请重新读取快照")
        cursor = int(raw)
        with store.open() as db:
            validate_cursor(db, key, session, cursor)
        return StreamingResponse(frames(store, bus, key, session, cursor), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/runs/{run_id}/events")
    def run_stream(request: Request, run_id: str, after_seq: str = "0"):
        """运行终态排空后显式结束订阅。

        Args:
            request: 请求对象。
            run_id: 运行编号。
            after_seq: 查询游标。
        Returns:
            运行事件流。
        Raises:
            无主动异常。
        """
        return stream(request, run_id, False, after_seq)

    @app.get("/api/sessions/{session_id}/events")
    def session_stream(request: Request, session_id: str, after_seq: str = "0"):
        """跨轮持续订阅会话。

        Args:
            request: 请求对象。
            session_id: 会话编号。
            after_seq: 查询游标。
        Returns:
            会话事件流。
        Raises:
            无主动异常。
        """
        return stream(request, session_id, True, after_seq)

    def folder(rid):
        """依据数据库映射定位真实工作区。

        Args:
            rid: 当前运行号。
        Returns:
            工作区路径。
        Raises:
            无主动异常。
        """
        with store.open() as db:
            return store.folder(row(db, rid))

    @app.get("/api/runs/{run_id}/files")
    def listing(run_id: str):
        """列出公开文件。

        Args:
            run_id: 运行编号。
        Returns:
            文件索引。
        Raises:
            无主动异常。
        """
        return views.files(folder(run_id))

    @app.get("/api/runs/{run_id}/files/content")
    def content(run_id: str, path: str, start_line: int = 1, end_line: int | None = None, sha256: str | None = None):
        """读取闭区间行范围。

        Args:
            run_id: 运行编号。
            path: 相对文件路径。
            start_line: 起始行。
            end_line: 结束行。
            sha256: 预期内容摘要。
        Returns:
            版本绑定的文件内容。
        Raises:
            无主动异常。
        """
        return views.read(folder(run_id), path=path, offset=start_line-1, sha256=sha256,
                          limit=200 if end_line is None else end_line-start_line+1)

    @app.get("/api/runs/{run_id}/artifacts/{artifact_id}")
    def artifact(run_id: str, artifact_id: str, offset: int = 0, limit: int = 200):
        """按不透明标识分页。

        Args:
            run_id: 运行编号。
            artifact_id: 传入的 artifact_id 参数。
            offset: 分页偏移量。
            limit: 最大行数。
        Returns:
            产物内容。
        Raises:
            无主动异常。
        """
        return views.read(folder(run_id), action=artifact_id, offset=offset, limit=limit)

    @app.get("/api/approvals")
    def approvals(status: str = ""):
        """隔离澄清消息并按审批状态筛选。

        Args:
            status: 目标状态。
        Returns:
            审批列表。
        Raises:
            无主动异常。
        """
        with store.open() as db:
            return [json.loads(x[0]) for x in db.execute("""SELECT body FROM cards
                WHERE json_extract(body,'$.tool') IS NOT NULL AND (?='' OR json_extract(body,'$.status')=?)
                ORDER BY rowid DESC""", (status, status))]

    @app.get("/api/approvals/{key}")
    def approval(key: str):
        """读取冻结审批详情。

        Args:
            key: 资源标识。
        Returns:
            审批卡。
        Raises:
            Fault: 卡片不是审批。
        """
        with store.open() as db:
            card = get_card(db, key)
            if "tool" not in card:
                raise Fault(404, "审批不存在")
            return card

    @app.post("/api/approvals/{key}/decision")
    def decision(key: str, body: Decision):
        """校验绑定字段，成功时排队续跑。

        Args:
            key: 资源标识。
            body: 请求体。
        Returns:
            当前决定。
        Raises:
            Fault: 卡片已过期或版本冲突。
        """
        with store.open(True) as db:
            result = approve(db, key, body.model_dump())
        if result["status"] == "expired":
            # 先提交卡片失效和解挂事件，再返回 410，抛异常不能回滚终态。
            raise Fault(410, "审批已过期", "请重新发起回归")
        worker.wake.set()
        return result

    @app.get("/api/registry/runs")
    def ledger():
        """查询跨工作区公开实验。

        Args:
            无。
        Returns:
            实验列表。
        Raises:
            无主动异常。
        """
        return views.ledger(store)

    @app.get("/api/registry/runs/{key}/compare")
    def compare(key: str, baseline: str):
        """只返回原实验绑定的真实配对记录。

        Args:
            key: 资源标识。
            baseline: 对照基线。
        Returns:
            逐例对照。
        Raises:
            Fault: 基线或实验不存在。
        """
        for item in ledger():
            if item["registry_run_id"] == key and item["baseline_id"] == baseline:
                return item
        raise Fault(404, "实验与基线不匹配")

    @app.get("/api/runs/{run_id}/trace")
    def trace(run_id: str):
        """读取运行区间。

        Args:
            run_id: 运行编号。
        Returns:
            公开区间列表。
        Raises:
            无主动异常。
        """
        with store.open() as db:
            row(db, run_id)
            return spans(db, run_id)

    mount(app, Path(dist) if dist else Path(__file__).resolve().parents[3] / "frontend/dist")
    return app
