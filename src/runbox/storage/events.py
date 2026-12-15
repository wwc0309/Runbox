"""持久化会话、运行与双游标日志。所有投影与对应事件共享提交边界。"""

import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from runbox.storage.database import transaction

DDL = """
CREATE TABLE IF NOT EXISTS sessions(
 session_id TEXT PRIMARY KEY,title TEXT,dataset TEXT,workspace_path TEXT,status TEXT,
 turn_count INTEGER,active_run_id TEXT,session_memory_json TEXT,total_usage_json TEXT,
 created_at TEXT,updated_at TEXT,source TEXT);
CREATE TABLE IF NOT EXISTS runs(
 run_id TEXT PRIMARY KEY,session_id TEXT REFERENCES sessions,turn_index INTEGER,
 task_kind TEXT,goal TEXT,dataset TEXT,config_json TEXT,phase TEXT,status TEXT,
 usage_json TEXT,steps INTEGER,elapsed INTEGER,created_at TEXT,updated_at TEXT,source TEXT,
 memory_json TEXT,pending_id TEXT,resume_json TEXT,UNIQUE(session_id,turn_index));
CREATE TABLE IF NOT EXISTS session_messages(
 message_id TEXT PRIMARY KEY,client_msg_id TEXT UNIQUE,session_id TEXT,turn_index INTEGER,
 run_id TEXT,role TEXT,mode TEXT,content TEXT,status TEXT,ts TEXT);
CREATE TABLE IF NOT EXISTS pending_user_inputs(
 input_id TEXT PRIMARY KEY,client_msg_id TEXT UNIQUE,session_id TEXT,run_id TEXT,
 turn_index INTEGER,content TEXT,status TEXT,created_at TEXT,injected_at TEXT,after_call_id TEXT);
CREATE TABLE IF NOT EXISTS run_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,seq INTEGER,source_key TEXT,
 event_schema INTEGER DEFAULT 1,type TEXT,ts TEXT,payload_json TEXT,
 UNIQUE(run_id,seq),UNIQUE(run_id,source_key));
CREATE TABLE IF NOT EXISTS session_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT,session_id TEXT,session_seq INTEGER,source_key TEXT,
 run_id TEXT,turn_index INTEGER,run_seq INTEGER,event_schema INTEGER DEFAULT 1,
 type TEXT,ts TEXT,payload_json TEXT,UNIQUE(session_id,session_seq),UNIQUE(session_id,source_key));
CREATE TABLE IF NOT EXISTS trace_spans(
 span_id TEXT PRIMARY KEY,parent_span_id TEXT,trace_id TEXT,run_id TEXT,session_id TEXT,
 kind TEXT,name TEXT,status TEXT,started_at INTEGER,ended_at INTEGER,duration_ms INTEGER,
 attrs_json TEXT,error_code TEXT,error_message TEXT,seq INTEGER);
CREATE INDEX IF NOT EXISTS trace_run ON trace_spans(run_id,seq);
CREATE INDEX IF NOT EXISTS pending_run ON pending_user_inputs(run_id,status);
CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY,run_id TEXT,body TEXT,expires_at INTEGER);
"""

DEFAULT = dict(model="offline", thinking=False, max_calls=30, deadline=300, sandbox="restricted_docker")
TERMINAL = {"completed", "cancelled", "interrupted", "failed", "budget_exhausted", "model_error"}
PRIVATE = re.compile(r"provider_state|reasoning_content|api[_-]?key|hmac[_-]?(secret|key)|"
                     r"\bsignature\b|\bclaims\b|\bnonce\b|bearer\s|sk-[\w-]{10,}|"
                     r"\b(?:token|environ|env|secret|password|authorization)\b\s*['\"]?\s*[:=]|"
                     r"\b[A-Z][A-Z0-9_]{2,}=[^\s]+", re.I)


def clean(value):
    """拒绝把凭证样式的自由文本带入公开数据。

    Args:
        value: 待处理的值。
    Returns:
        可公开的文本。
    Raises:
        无主动异常。
    """
    return "[已隐藏敏感内容]" if PRIVATE.search(value) else value


def usage(raw=None):
    """从模型统计中仅选取公开计数，保留未知推理量。

    Args:
        raw: 原始统计数据。
    Returns:
        用量字典。
    Raises:
        无主动异常。
    """
    raw = raw or {}
    return dict(input_tokens=raw.get("input_tokens") or 0, output_tokens=raw.get("output_tokens") or 0,
                total_tokens=raw.get("total_tokens") or 0, cached_tokens=raw.get("cached_tokens") or 0,
                reasoning_tokens=raw.get("reasoning_tokens"))


def now():
    """生成供浏览器解析的统一时间戳。

    Args:
        无。
    Returns:
        带时区的字符串。
    Raises:
        无主动异常。
    """
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def uid():
    """生成与用户输入无关的持久标识。

    Args:
        无。
    Returns:
        随机十六进制串。
    Raises:
        无主动异常。
    """
    return uuid4().hex


class Fault(Exception):
    """只携带可对用户展示的信息，底层异常不进入响应。"""

    def __init__(self, status=409, message="状态或版本已变化", hint="请刷新快照后重试"):
        """保存业务冲突与恢复建议。

        Args:
            status: 目标状态。
            message: 公开提示。
            hint: 可执行提示。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.status = status
        code = {400: "INVALID_INPUT", 404: "NOT_FOUND", 409: "CONFLICT", 410: "EXPIRED",
                405: "METHOD_NOT_ALLOWED", 500: "INTERNAL_ERROR"}.get(status, "REQUEST_ERROR")
        self.body = {"error": dict(code=code, message=message, hint=hint)}


def row(db, key, session=False):
    """按主键定位一条投影。

    Args:
        db: 已开启事务的数据库连接。
        key: 资源标识。
        session: 会话投影或会话流标记。
    Returns:
        数据库行。
    Raises:
        Fault: 未找到资源。
    """
    sql = "SELECT * FROM sessions WHERE session_id=?" if session else "SELECT * FROM runs WHERE run_id=?"
    item = db.execute(sql, (key,)).fetchone()
    if not item:
        raise Fault(404, "资源不存在", "请检查标识")
    return item


def summary(item):
    """按领域类型输出摘要，排除恢复指令和内部标记。

    Args:
        item: 当前记录。
    Returns:
        公开会话或运行。
    Raises:
        无主动异常。
    """
    data = dict(item)
    if "run_id" in data:
        for name in ("session_id", "turn_index", "memory_json", "resume_json", "pending_id", "created_at"):
            data.pop(name)
        data.update(config=json.loads(data.pop("config_json")), usage=json.loads(data.pop("usage_json")))
    else:
        data.pop("session_memory_json")
        data.update(total_usage=json.loads(data.pop("total_usage_json")))
        if not data["active_run_id"]:
            data.pop("active_run_id")
    return data


def emit(db, rid, kind, payload, *, sid=None, source=None):
    """为运行及其会话递增游标，同源重入复用原序号。

    Args:
        db: 已开启事务的数据库连接。
        rid: 当前运行号。
        kind: 业务类型。
        payload: 公开载荷。
        sid: 会话标识。
        source: 幂等来源标识。
    Returns:
        运行或会话序号。
    Raises:
        Fault: 运行不存在。
    """
    ts, seq, turn = now(), None, None
    source = source or uid()
    body = json.dumps(payload, ensure_ascii=False)
    if rid:
        run = row(db, rid)
        sid, turn = run["session_id"], run["turn_index"]
        existing = db.execute("SELECT seq FROM run_events WHERE run_id=? AND source_key=?",
                              (rid, source)).fetchone()
        if existing:
            return existing[0]
        # BEGIN IMMEDIATE 已串行化写入，序号不会因回滚而出现空洞。
        seq = db.execute("SELECT coalesce(max(seq),0)+1 FROM run_events WHERE run_id=?", (rid,)).fetchone()[0]
        db.execute("INSERT INTO run_events VALUES(NULL,?,?,?,1,?,?,?)", (rid, seq, source, kind, ts, body))
        db.execute("UPDATE runs SET updated_at=? WHERE run_id=?", (ts, rid))
    if sid:
        outer = db.execute("SELECT coalesce(max(session_seq),0)+1 FROM session_events WHERE session_id=?",
                           (sid,)).fetchone()[0]
        db.execute("INSERT INTO session_events VALUES(NULL,?,?,?,?,?,?,1,?,?,?)",
                   (sid, outer, (rid or "") + ":" + source, rid or "", turn, seq, kind, ts, body))
        db.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (ts, sid))
    return seq if rid else outer


def events(db, key, session=False, cursor=0, limit=-1):
    """按单个游标有序读取已提交前缀。

    Args:
        db: 已开启事务的数据库连接。
        key: 资源标识。
        session: 会话投影或会话流标记。
        cursor: 已确认的事件序号。
        limit: 最大行数。
    Returns:
        事件信封列表。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    sql = ("SELECT * FROM session_events WHERE session_id=? AND session_seq>? ORDER BY session_seq"
           if session else "SELECT * FROM run_events WHERE run_id=? AND seq>? ORDER BY seq")
    result = []
    for event in db.execute(sql + " LIMIT ?", (key, cursor, limit)):
        seq = event["session_seq" if session else "seq"]
        record = dict(event_schema=1, run_id=event["run_id"], seq=seq, ts=event["ts"], source="offline",
                      type=event["type"], payload=json.loads(event["payload_json"]))
        if session:
            record.update(session_id=key, session_seq=seq)
            if event["run_seq"]:
                record.update(turn_index=event["turn_index"], run_seq=event["run_seq"])
        result.append(record)
    return result


def snapshot(db, key, session=False):
    """从同一读事务构建投影、会话轮次和事件高水位。

    Args:
        db: 已开启事务的数据库连接。
        key: 资源标识。
        session: 会话投影或会话流标记。
    Returns:
        完整快照。
    Raises:
        Fault: 标识不存在。
    """
    item = row(db, key, session)
    log = events(db, key, session)
    result = dict(summary(item), events=log, last_seq=log[-1]["seq"] if log else 0)
    if session:
        turns = {}
        for event in log:
            p = event["payload"]
            if event["type"] == "turn.started":
                turns[event["run_id"]] = dict(p, steering_queue=[], events=events(db, event["run_id"]))
            if event["type"].startswith("clarification."):
                turns[event["run_id"]]["clarification"] = p
        for msg in db.execute("SELECT * FROM session_messages WHERE session_id=? AND status='queued'", (key,)):
            turns[msg["run_id"]]["steering_queue"].append(dict(msg))
        result.update(turns=list(turns.values()), session_memory=json.loads(item["session_memory_json"]))
    elif item["pending_id"]:
        result["pending_id"] = item["pending_id"]
    return result


class Store:
    """管理独立连接，保证唤醒只发生在短事务成功提交之后。"""

    def __init__(self, root, notify):
        """在宿主目录初始化增量表。

        Args:
            root: 宿主数据目录。
            notify: 提交后的唤醒回调。
        Returns:
            无。
        Raises:
            OSError: 目录不可用。
        """
        self.root = root.resolve()
        self.root.mkdir(exist_ok=True, parents=True)
        self.notify = notify
        with transaction(self.root) as db:
            db.executescript(DDL)

    @contextmanager
    def open(self, write=False):
        """读时固定快照，写时串行认领并在提交后广播。

        Args:
            write: 是否申请写锁。
        Returns:
            独立连接。
        Raises:
            sqlite3.Error: 事务失败。
        """
        with transaction(self.root, write=write) as db:
            if not write:
                db.execute("BEGIN")
            yield db
            changed = db.total_changes
        if write and changed:
            self.notify()

    def folder(self, run):
        """只接受数据库内宿主生成的工作区身份。

        Args:
            run: 持久运行投影。
        Returns:
            工作区路径。
        Raises:
            PermissionError: 根目录被重定向。
        """
        path = self.root / "workspaces" / (run["session_id"] or run["run_id"])
        if path.resolve() != path:
            raise PermissionError()
        return path
