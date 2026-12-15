"""分库管理运行时与实验台账，短事务只负责状态转换。"""

import json
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4

HOST = """
CREATE TABLE IF NOT EXISTS pending_actions(
 action_id TEXT PRIMARY KEY, task_id TEXT, approval_version INTEGER, kind TEXT,
 call_id TEXT, summary TEXT, payload TEXT, status TEXT, expires_at INTEGER,
 decision_ref TEXT, answer TEXT, result TEXT,
 UNIQUE(task_id,approval_version), UNIQUE(task_id,call_id));
CREATE TABLE IF NOT EXISTS cancellation_flags(task_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS sandbox_runs(
 task_id TEXT, action_id TEXT, run_id TEXT UNIQUE, container_name TEXT,
 container_id TEXT, status TEXT, mode TEXT, PRIMARY KEY(task_id,action_id));
"""
LEDGER = """
CREATE TABLE IF NOT EXISTS consumed_nonces(
 nonce TEXT PRIMARY KEY, expires_at INTEGER, task_id TEXT, consumed_at INTEGER);
CREATE TABLE IF NOT EXISTS regression_runs(
 idempotency_key TEXT UNIQUE, registry_run_id TEXT PRIMARY KEY, task_id TEXT,
 patch_sha256 TEXT, baseline_sha256 TEXT, identity TEXT, status TEXT,
 metrics_json TEXT, case_diffs_json TEXT, created_at INTEGER, updated_at INTEGER);
"""


def connect(root, name="host_runtime"):
    """只在工作区私有目录打开指定用途的数据库。

    Args:
        root: 任务工作区。
        name: 库的逻辑名称。
    Returns:
        设置统一连接策略的连接，调用方负责关闭。
    Raises:
        ValueError: 库名未知。
        sqlite3.Error: 数据库不可用。
    """
    private = root / ".runbox"
    if name not in {"host_runtime", "eval_registry", "checkpoints"}:
        raise ValueError("未知数据库")
    private.mkdir(exist_ok=True)
    path = private / (name + ".db")
    if path.resolve() != path or path.is_symlink():
        raise PermissionError("私有库路径异常")
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute("PRAGMA busy_timeout=5000")
    if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
        db.close()
        raise sqlite3.OperationalError("无法启用 WAL")
    db.execute("PRAGMA foreign_keys=ON")
    if name != "checkpoints":
        db.row_factory = sqlite3.Row
        db.executescript(HOST if name == "host_runtime" else LEDGER)
    return db


@contextmanager
def transaction(root, *, ledger=False, write=False):
    """提交或回滚一个短事务并释放连接。

    Args:
        root: 工作区。
        ledger: 是否使用实验库。
        write: 是否预先获取写锁。
    Returns:
        供上下文使用的连接。
    Raises:
        sqlite3.Error: 打开或提交失败。
    """
    db = connect(root, "eval_registry" if ledger else "host_runtime")
    try:
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def cancelled(db, task):
    """在当前事务检查取消事实。

    Args:
        db: 宿主连接。
        task: 任务标识。
    Returns:
        是否已取消。
    Raises:
        sqlite3.Error: 查询失败。
    """
    return bool(db.execute("SELECT 1 FROM cancellation_flags WHERE task_id=?", (task,)).fetchone())


def cancel(root, task):
    """一次性冻结尚未派发的动作，保留在途和终态事实。

    Args:
        root: 工作区。
        task: 任务标识。
    Returns:
        本次是否首次取消。
    Raises:
        sqlite3.Error: 事务失败。
    """
    with transaction(root, write=True) as db:
        first = db.execute("INSERT OR IGNORE INTO cancellation_flags VALUES(?)", (task,))
        db.execute("""UPDATE pending_actions SET status='cancelled',
                   decision_ref=coalesce(decision_ref,lower(hex(randomblob(16))))
                   WHERE task_id=? AND status IN ('pending','approved','answered')""", (task,))
        return bool(first.rowcount)


def lookup(root, key=None):
    """按稳定键对账或倒序列出最近实验。

    Args:
        root: 工作区。
        key: 可选幂等键。
    Returns:
        脱离连接的结果列表。
    Raises:
        sqlite3.Error: 查询失败。
    """
    with transaction(root, ledger=True) as db:
        rows = db.execute("SELECT * FROM regression_runs WHERE idempotency_key=?", (key,)) if key else (
            db.execute("SELECT * FROM regression_runs ORDER BY rowid DESC LIMIT 50"))
        result = []
        for row in rows:
            data = dict(row)
            for field in ("metrics", "case_diffs"):
                data[field] = json.loads(data.pop(field + "_json") or "null")
            result.append(data)
        return result


def reserve(root, request, claims):
    """原子消费随机数并竞争唯一执行权。

    Args:
        root: 工作区。
        request: 已核验的请求。
        claims: 已验签声明。
    Returns:
        仅首次认领返回真。
    Raises:
        PermissionError: 过期、重放或同键异参。
        sqlite3.Error: 事务失败。
    """
    key = request.idempotency_key
    with transaction(root, ledger=True, write=True) as db:
        now = int(time.time())
        if claims["expires_at"] <= now:
            raise PermissionError("expired")
        try:
            db.execute("INSERT INTO consumed_nonces VALUES(?,?,?,?)",
                       (claims["nonce"], claims["expires_at"], request.task_id, now))
        except sqlite3.IntegrityError:
            raise PermissionError("replay") from None
        # 冲突只允许复用相同动作。即使复用，新的合法随机数也必须消费。
        inserted = db.execute("""INSERT INTO regression_runs
            VALUES(?,?,?,?,?,?,'reserved',NULL,NULL,?,?)
            ON CONFLICT(idempotency_key) DO NOTHING""",
            (key, uuid4().hex, request.task_id, request.args.candidate_patch_sha256,
             request.args.baseline_patch_sha256, request.identity(), now, now))
        if not inserted.rowcount:
            row = db.execute("SELECT identity FROM regression_runs WHERE idempotency_key=?", (key,)).fetchone()
            if row[0] != request.identity():
                raise PermissionError("conflict")
        return bool(inserted.rowcount)


def finish(root, key, metrics, changes):
    """只从预留态提交一次真实结果。

    Args:
        root: 工作区。
        key: 业务键。
        metrics: 指标，失败时为空。
        changes: 逐例变化。
    Returns:
        无返回值。
    Raises:
        RuntimeError: 预留缺失或重复提交。
    """
    with transaction(root, ledger=True, write=True) as db:
        changed = db.execute("""UPDATE regression_runs SET status=?, metrics_json=?,
            case_diffs_json=?, updated_at=? WHERE idempotency_key=? AND status='reserved'""",
            ("committed" if metrics else "failed", json.dumps(metrics), json.dumps(changes),
             int(time.time()), key))
        if not changed.rowcount:
            raise RuntimeError("预留状态冲突")
