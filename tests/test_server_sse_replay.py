"""服务端异步并发、断点 SSE 与只读回放集成测试。使用独立 SQLite、回环 HTTP、离线模型及真实受限执行器。"""

import asyncio
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage, ToolMessage

from runbox.cli.audit import turn
from runbox.domain import ToolResult
from runbox.llm import atomic_message_groups
from runbox.mcp.client import Gateway
from runbox.runtime.tools import ToolRegistry
from runbox.sandbox.executor import SandboxExecutor
from runbox.server.app import create_app
from runbox.server.sse import Bus, frames
from runbox.server.worker import Offline
from runbox.storage.database import transaction
from runbox.storage.events import DEFAULT, Store, emit
from runbox.storage.turns import start, transition
from runbox.trace.collector import sandbox
from runbox.trace.replay import replay


def wait(api, rid, status="completed"):
    """有界等待异步投影，并在失败时给出无敏感数据的定位。

    Args:
        api: 测试客户端。
        rid: 当前运行号。
        status: 目标状态。
    Returns:
        目标快照。
    Raises:
        AssertionError: 状态异常或超时。
    """
    for _ in range(800):
        result = api.get("/api/runs/"+rid).json()
        if result["status"] == status:
            return result
        if result["status"] in ("failed", "model_error", "budget_exhausted"):
            break
        time.sleep(.05)
    errors = api.app.state.worker.errors if hasattr(api, "app") else {}
    raise AssertionError((result["status"], errors, result["events"][-3:]))


def create(api, content, client="first"):
    """提交带幂等键的首轮。

    Args:
        api: 测试客户端。
        content: 用户文本。
        client: 客户端消息键。
    Returns:
        会话和运行标识。
    Raises:
        无主动异常。
    """
    result = api.post("/api/sessions", json=dict(content=content, client_msg_id=client)).json()
    return result["session_id"], result["run_id"]


def binding(card, decision="approve"):
    """仅从已展示的审批数据形成正式决定。

    Args:
        card: 冻结的交互卡片。
        decision: 结构化决定。
    Returns:
        版本绑定输入。
    Raises:
        无主动异常。
    """
    return dict(decision=decision, **{k: card[k] for k in (
        "approval_version", "canonical_args_sha256", "idempotency_key")})


def test_real_attribution_and_replay(tmp_path, monkeypatch):
    """验证真实受限统计、产物分页、哈希校验、SPA 与零调用回放。

    Args:
        tmp_path: 独立临时目录。
        monkeypatch: 测试替换夹具。
    Returns:
        无。
    Raises:
        AssertionError: 交付不一致。
    """
    with TestClient(create_app(tmp_path)) as api:
        assert "text/html" in api.get("/").headers["content-type"]
        assert api.get("/sessions/anything").text == api.get("/").text
        assert "/assets/" in api.get("/").text
        for endpoint in ("sessions", "runs", "approvals", "registry/runs"):
            assert api.get("/api/" + endpoint).json() == []
        sid, rid = create(api, "统计失败分布")
        assert create(api, "统计失败分布") == (sid, rid)
        result = wait(api, rid)
        base = "/api/runs/" + rid
        trace = api.get(base+"/trace").json()
        assert {"plan", "tool", "llm", "sandbox"} <= {x["kind"] for x in trace}
        assert all(x["attrs"]["ttft_ms"] is None and not x["attrs"]["ttft_observed"]
                   for x in trace if x["kind"] == "llm")
        assert all(x["parent"] in {s["id"] for s in trace} for x in trace if x["kind"] == "sandbox")
        assert "provider_state" not in json.dumps([trace, result])
        index = api.get(base+"/files").json()
        item = next(x for x in index if x["path"].startswith("artifacts/") and x["path"].endswith("metrics.json"))
        url = base+"/files/content"
        params = dict(path=item["path"], start_line=1, end_line=1, sha256=item["sha256"])
        text = api.get(url, params=params).json()["content"]
        assert text and api.get(base+"/artifacts/"+item["artifact_id"]+"?limit=1").json()["content"] == text
        assert api.get(url, params=dict(params, sha256="stale")).status_code == 409
        for name in ("../private", ".runbox/host_runtime.db", "C:/windows/file"):
            assert api.get(url, params=dict(path=name)).status_code == 404
        stream = api.get(base+"/events?after_seq=1", headers={"Last-Event-ID": "3"}).text
        assert stream.startswith("id: 4\n") and stream.endswith("event: end\ndata: {}\n\n")
        assert api.get(base+"/events?after_seq=2").text.startswith("id: 3\n")
        for cursor in ("-1", "999999", "bad"):
            assert api.get(base+"/events?after_seq="+cursor).status_code == 400

    def forbidden(*args, **kwargs):
        """禁止回放触发任何业务执行。

        Args:
            *args: 传入的 *args 参数。
            **kwargs: 传入的 **kwargs 参数。
        Returns:
            无。
        Raises:
            AssertionError: 调用即失败。
        """
        raise AssertionError("回放调用了执行器")

    for target, name in ((Offline, "generate"), (ToolRegistry, "execute"), (SandboxExecutor, "run_python"),
                         (Gateway, "exchange"), (Gateway, "dispatch")):
        monkeypatch.setattr(target, name, forbidden)
    recorded = replay(tmp_path, rid)
    assert recorded["events"] == result["events"] and recorded["spans"] == trace
    assert recorded["replay_tokens"] == 0 and all(x["status"] == "ok" for x in recorded["artifacts"])
    assert replay(tmp_path, rid, 3)["events"] == result["events"][:3]
    file = tmp_path / "workspaces" / sid / item["path"]
    file.write_text("changed")
    assert any(x["status"] == "mismatch" for x in replay(tmp_path, rid)["artifacts"])
    file.unlink()
    assert any(x["status"] == "missing" for x in replay(tmp_path, rid)["artifacts"])


def test_resume_and_registry(tmp_path):
    """验证重建后审批原样恢复、自然语言隔离与并发批准仅执行一次。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 审批或台账不符。
    """
    with TestClient(create_app(tmp_path)) as api:
        sid, rid = create(api, "发起回归")
        pending = wait(api, rid, "pending_approval")
        card = api.get("/api/approvals?status=pending").json()[0]
        assert pending["pending_id"] == card["id"]
    with TestClient(create_app(tmp_path)) as api:
        assert api.get("/api/runs/"+rid).json() == pending
        endpoint = "/api/approvals/"+card["id"]
        assert api.get(endpoint).json() == card and card["valid"]
        assert card["patch_sha256"] == card["audit"]["audited_artifacts"]["candidate_patch.yaml"]
        assert card["baseline"] != card["candidate"]
        messages = f"/api/sessions/{sid}/messages"
        assert api.post(messages, json=dict(content="同意执行", mode="follow_up", client_msg_id="yes")).is_success
        assert api.get("/api/runs/"+rid).json()["events"][-1]["type"] == "notice"
        assert not api.get("/api/registry/runs").json()
        url = endpoint+"/decision"
        data = binding(card)
        for k, v in (("approval_version", 42), ("canonical_args_sha256", "wrong"), ("idempotency_key", "wrong")):
            assert api.post(url, json={**data, k: v}).status_code == 409
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: api.post(url, json=data), range(2)))
        assert all(x.is_success for x in responses)
        wait(api, rid)
        record, = api.get("/api/registry/runs").json()
        assert sum(c["after"] == "none" for c in record["cases"]) == 5
        assert len(record["cases"]) == 8 and record["candidate"] == .625 and not record["gate_passed"]
        assert api.get("/api/registry/runs/"+record["registry_run_id"]+"/compare",
                       params={"baseline": record["baseline_id"]}).json() == record
        assert api.get(endpoint).json()["status"] == "consumed"
        assert {"approval", "mcp"} <= {x["kind"] for x in api.get("/api/runs/"+rid+"/trace").json()}
        assert api.post(url, json=binding(card, "reject")).status_code == 409


def test_expiry_and_reject(tmp_path):
    """验证拒绝和过期都不启动实验。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 产生未授权执行。
    """
    with TestClient(create_app(tmp_path)) as api:
        for action in ("reject", "expire"):
            rid = api.post("/api/runs", json=dict(task_kind="regression", goal="回归")).json()["run_id"]
            key = wait(api, rid, "pending_approval")["pending_id"]
            url = "/api/approvals/"+key
            card = api.get(url).json()
            if action == "expire":
                with transaction(tmp_path, write=True) as db:
                    db.execute("UPDATE cards SET expires_at=0 WHERE id=?", (key,))
                assert api.post(url+"/decision", json=binding(card)).status_code == 410
                assert api.get(url).json()["status"] == "expired"
            else:
                assert api.post(url+"/decision", json=binding(card, "reject")).is_success
                wait(api, rid)
        assert not api.get("/api/registry/runs").json()


def test_clarify_followup_and_audit(tmp_path):
    """验证单槽挂起释放、跨轮记忆、同版审计与消息并发去重。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 轮次或记忆丢失。
    """
    with TestClient(create_app(tmp_path, workers=1)) as api:
        sid, rid = create(api, "请先澄清")
        wait(api, rid, "interrupted")
        base = "/api/sessions/"+sid
        assert api.get(base).json()["status"] == "waiting_clarification"
        _, other = create(api, "澄清", "second")
        wait(api, other, "interrupted")
        assert api.post("/api/runs/"+other+"/cancel").status_code == 204
        reply = dict(mode="clarification_reply", content="样本四", target_run_id=rid, client_msg_id="reply")
        assert api.post(base+"/messages", json=reply).json()["run_id"] == rid
        wait(api, rid)
        msg = dict(mode="follow_up", content="审计并修订", client_msg_id="audit")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: api.post(base+"/messages", json=msg).json(), range(2)))
        assert sorted(x["deduplicated"] for x in results) == [False, True]
        next_id = results[0]["run_id"]
        assert next_id != rid
        wait(api, next_id)
        info = api.get(base).json()
        assert info["turn_count"] == len(info["turns"]) == 2
        assert info["turns"][0]["clarification"]["status"] == "answered"
        assert "样本四" in info["session_memory"]["历史"][0]
        assert (tmp_path / "workspaces" / sid / "attribution.md").is_file()
        assert any(x["kind"] == "audit" for x in api.get(f"/api/runs/{next_id}/trace").json())
        with transaction(tmp_path) as db:
            frozen = db.execute("SELECT memory_json FROM runs WHERE run_id=?", (next_id,)).fetchone()[0]
            assert "样本四" in json.loads(frozen)["历史"][0]
        assert api.get("/api/sessions?search=请先&limit=1").json()[0]["session_id"] == sid
        assert api.get("/api/runs?kind=audit_revision").json()[0]["run_id"] == next_id


@contextmanager
def live(app):
    """通过随机回环端口验证真实分块传输，禁用代理配置。

    Args:
        app: FastAPI。
    Returns:
        本机 HTTP 客户端。
    Raises:
        AssertionError: 启停超时。
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        service = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none", timeout_graceful_shutdown=3))
        thread = threading.Thread(target=service.run, kwargs=dict(sockets=[sock]), daemon=True)
        thread.start()
        try:
            for _ in range(500):
                if service.started:
                    break
                time.sleep(.02)
            assert service.started
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as api:
                yield api
        finally:
            service.should_exit = True
            thread.join(15)
            assert not thread.is_alive()


def test_http_reconnect(tmp_path):
    """重启真实 HTTP 实例，两个游标均能重新得到同一版本。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 断点丢失。
    """
    with live(create_app(tmp_path)) as api:
        sid, rid = create(api, "候选回归")
        info = wait(api, rid, "pending_approval")
        assert "/assets/" in api.get("/").text
    with live(create_app(tmp_path)) as api:
        for path in ("/api/runs/"+rid, "/api/sessions/"+sid):
            log = api.get(path).json()["events"]
            event = next(x for x in log if x["type"] == "approval.requested")
            with api.stream("GET", path+"/events?after_seq=0", headers={"Last-Event-ID": str(event["seq"]-1)}) as resp:
                lines = resp.iter_lines()
                assert next(lines) == "id: "+str(event["seq"])
                assert next(lines) == "event: approval.requested"
                assert json.loads(next(lines)[6:]) == event
                assert event["payload"]["id"] == info["pending_id"]
        assert api.get("/api/runs/"+rid).json()["status"] == "pending_approval"


def test_safe_point(tmp_path, monkeypatch):
    """暂停首个工具，确认第二个工具完成后才注入一次，并传入模型。

    Args:
        tmp_path: 独立临时目录。
        monkeypatch: 测试替换夹具。
    Returns:
        无。
    Raises:
        AssertionError: 原子组或队列损坏。
    """
    entered, release = threading.Event(), threading.Event()
    inputs = []
    original = ToolRegistry.execute

    def slow(self, call, context):
        """在工具内部制造可控等待。

        Args:
            call: 工具调用标识。
            context: 当前任务上下文。
        Returns:
            真实工具结果。
        Raises:
            AssertionError: 等待超时。
        """
        if not entered.is_set():
            entered.set()
            assert release.wait(15)
        return original(self, call, context)

    class Probe:
        """捕获下一轮完整模型输入。"""

        async def generate(self, request):
            """生成一次双调用和一次普通回答。

            Args:
                request: 请求对象。
            Returns:
                离线模型回合。
            Raises:
                无主动异常。
            """
            inputs.append(request.messages)
            if len(inputs) == 1:
                return turn(("list_files", {}), ("read_file", {"path": "eval_spec.md"}))
            return turn(text="已追加")

    monkeypatch.setattr(ToolRegistry, "execute", slow)
    with TestClient(create_app(tmp_path, model=lambda run: Probe())) as api:
        sid, rid = create(api, "读取文件")
        path = f"/api/sessions/{sid}"
        try:
            assert entered.wait(10)
            msg = dict(mode="queue_steering", content="请特别核对第四条", client_msg_id="more", target_run_id=rid)
            assert api.post(path+"/messages", json=msg).json()["message"]["status"] == "queued"
            assert api.post(path+"/messages", json=msg).json()["deduplicated"]
            assert api.post(path+"/messages", json=dict(msg, target_run_id="wrong")).status_code == 409
            assert api.get(path).json()["turns"][0]["steering_queue"]
            assert len(inputs) == 1
        finally:
            release.set()
        result = wait(api, rid)
        atomic_message_groups(inputs[-1])
        replies = [x for x in inputs[-1] if isinstance(x, ToolMessage)]
        assert len(replies) == 2
        text, = [x for x in inputs[-1] if isinstance(x, HumanMessage) and x.content == msg["content"]]
        assert inputs[-1].index(text) > inputs[-1].index(replies[-1])
        events = result["events"]
        injected, = [x for x in events if x["type"] == "steering.injected"]
        assert injected["payload"]["after_call_id"] == replies[-1].tool_call_id
        assert max(x["seq"] for x in events if x["type"] == "tool.finished") < injected["seq"]
        assert not api.get(path).json()["turns"][0]["steering_queue"]


def test_live_heartbeat_and_cancel(tmp_path):
    """慢模型占用唯一执行槽时真实 HTTP 仍响应，断线不取消，显式取消冻结下一步。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 主循环阻塞。
    """
    entered, release = threading.Event(), threading.Event()

    class Slow:
        """可从测试线程释放的阻塞模型。"""

        async def generate(self, request):
            """模拟慢调用后尝试写入。

            Args:
                request: 请求对象。
            Returns:
                模型回合。
            Raises:
                无主动异常。
            """
            entered.set()
            release.wait(15)
            return turn(("write_file", {"path": "must-not-exist.md", "content": "禁止派发"}))

    app = create_app(tmp_path, model=lambda run: Slow(), workers=1)
    with live(app) as api:
        sid, rid = create(api, "慢调用")
        path = "/api/runs/"+rid
        try:
            assert entered.wait(10)
            assert api.get("/api/health").is_success
            snapshot = api.get(path).json()
            with api.stream("GET", path+"/events?after_seq="+str(snapshot["last_seq"])) as resp:
                assert next(resp.iter_lines()) == ": keepalive"
            assert api.get(path).json()["status"] == "running"
            assert api.post(path+"/cancel").status_code == 204
        finally:
            release.set()
        wait(api, rid, "cancelled")
        assert not (tmp_path / "workspaces" / sid / "must-not-exist.md").exists()
        with transaction(tmp_path) as db:
            assert db.execute("SELECT task_id FROM cancellation_flags").fetchone()[0] == rid


@pytest.mark.parametrize("drop", [False, True])
def test_lossless_backfill(tmp_path, drop):
    """历史补发中并发插入，查空后丢弃全部通知仍能补齐终态。

    Args:
        tmp_path: 独立临时目录。
        drop: 传入的 drop 参数。
    Returns:
        无。
    Raises:
        AssertionError: 序号重复或缺失。
    """
    bus = Bus()
    store = Store(tmp_path, (lambda: None) if drop else bus.notify)
    payload = dict(kind="retry", text="重试")
    with store.open(True) as db:
        rid, _ = start(db, "测试", "attribution", DEFAULT)
        for i in range(150):
            emit(db, rid, "notice", payload, source=str(i))
        emit(db, rid, "notice", payload, source="0")

    async def collect():
        """在真实异步生成器读取期间插入并检查帧。

        Args:
            无。
        Returns:
            无。
        Raises:
            AssertionError: 补发不完整。
        """
        ids = []
        async for frame in frames(store, bus, rid, False, 0, .05):
            if frame.startswith("id:"):
                ids.append(int(frame.splitlines()[0][4:]))
                if len(ids) == 10:
                    with store.open(True) as db:
                        emit(db, rid, "notice", payload)
            elif frame.startswith(":"):
                with store.open(True) as db:
                    transition(db, rid, "completed")
            else:
                assert frame == "event: end\ndata: {}\n\n"
        assert ids == list(range(1, 156))
        assert not bus.listeners

    asyncio.run(asyncio.wait_for(collect(), timeout=8))


@pytest.mark.parametrize("tool,raw,code,origin", [
    ("run_python", {"exit_code": 137, "run_id": "e"}, "oom", "execution"),
    ("run_python", {"exit_code": 1, "run_id": "e"}, "nonzero_exit", "execution"),
    ("get_execution", {"status": "FAILED", "exit_code": 1, "run_id": "e"}, None, None),
    ("get_execution", {}, "not_found", "query"),
])
def test_failure_origin(tool, raw, code, origin):
    """验证查询失败与回执内容分离，137 不冒充内存证据。

    Args:
        tool: 工具名称。
        raw: 原始统计数据。
        code: 传入的 code 参数。
        origin: 传入的 origin 参数。
    Returns:
        无。
    Raises:
        AssertionError: 分类错误。
    """
    result = ToolResult(call_id="x", data=raw, ok=False, error_code=code or "nonzero_exit")
    attrs, error = sandbox(tool, result, "e")
    assert attrs["execution_id"] == "e" and attrs.get("failure_origin") == origin and error == code
    assert (attrs.get("oom_evidence") == "suspected") == (code == "oom")


def test_contract_and_redaction(tmp_path):
    """校验 API 路由边界、错误体和私有字段拦截。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 公开接口泄漏。
    """
    with TestClient(create_app(tmp_path, dist=tmp_path/"missing")) as api:
        assert "npm run build" in api.get("/").text
        for path in ("/api/missing", "/api/runs/absent/events?after_seq=bad"):
            result = api.get(path)
            assert result.status_code == 404 and set(result.json()["error"]) == {"code", "message", "hint"}
        for value in ("provider_state", "HMAC_SECRET=fake", "Bearer synthetic", "API_KEY=fake"):
            response = api.post("/api/sessions", json=dict(content=value))
            assert response.status_code == 400 and value not in response.text
        assert api.get("/api/sessions").json() == []


def test_reconcile_and_retry(tmp_path):
    """重启隔离残留运行，重试使用新身份和原配置。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 误恢复旧动作。
    """
    store = Store(tmp_path, lambda: None)
    with store.open(True) as db:
        rid, _ = start(db, "澄清", "attribution", DEFAULT)
        transition(db, rid, "running")
    with TestClient(create_app(tmp_path)) as api:
        path = "/api/runs/"+rid
        assert api.get(path).json()["status"] == "interrupted"
        new = api.post(path+"/retry").json()["run_id"]
        assert new != rid and wait(api, new, "interrupted")["config"] == DEFAULT
        assert api.get("/api/runs?cursor="+new).json()[0]["run_id"] == rid


def test_cancel_running_docker(tmp_path):
    """经 HTTP 取消真实在途容器并检查沙箱持久取消回执。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 未启动或未终止。
    """
    class Sleep:
        """生成确定性阻塞脚本及运行请求。"""

        async def generate(self, request):
            """仅在测试工作区执行有界等待。

            Args:
                request: 请求对象。
            Returns:
                单个工具请求。
            Raises:
                无主动异常。
            """
            if not any(isinstance(m, ToolMessage) for m in request.messages):
                return turn(("write_file", {"path": "sleep.py", "content": "import time\ntime.sleep(30)"}))
            return turn(("run_python", {"script_path": "sleep.py", "input_paths": [], "timeout_seconds": 40}))

    with TestClient(create_app(tmp_path, model=lambda run: Sleep())) as api:
        sid, rid = create(api, "在途取消")
        folder = tmp_path/"workspaces"/sid
        for _ in range(400):
            if (folder/".runbox/host_runtime.db").is_file():
                with transaction(folder) as db:
                    item = db.execute("SELECT * FROM sandbox_runs WHERE task_id=?", (rid,)).fetchone()
                    if item and item["container_id"]:
                        break
            time.sleep(.05)
        else:
            raise AssertionError("未观察到容器运行")
        assert api.post(f"/api/runs/{rid}/cancel").status_code == 204
        wait(api, rid, "cancelled")
        record = folder/".runbox/executions"/item["run_id"]/"record.json"
        result = json.loads(record.read_text(encoding="utf-8"))
        assert result["error_code"] == "cancelled" and result["kill_attempted"]


def test_rollback_and_notify(tmp_path):
    """回滚后不能泄漏事件或唤醒，提交后其他连接应立即可见。

    Args:
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 事务边界错误。
    """
    seen = []

    def notify():
        """从独立连接验证通知时刻的提交事实。

        Args:
            无。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        with transaction(tmp_path) as db:
            seen.append(db.execute("SELECT count(*) FROM run_events").fetchone()[0])

    store = Store(tmp_path, notify)
    with pytest.raises(RuntimeError), store.open(True) as db:
        start(db, "回滚", "attribution", DEFAULT)
        raise RuntimeError("模拟回滚")
    assert not seen
    with store.open(True) as db:
        start(db, "提交", "attribution", DEFAULT)
    assert seen == [2]
