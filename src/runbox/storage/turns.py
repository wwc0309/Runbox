"""管理消息去重、挂起决策和运行状态机。"""

import json
import time
from datetime import datetime

from runbox.storage.events import DEFAULT, TERMINAL, Fault, emit, now, row, summary, uid, usage


def phase(db, rid, name):
    """同步阶段及其事件。

    Args:
        db: 已开启事务的数据库连接。
        rid: 当前运行号。
        name: 当前操作名称。
    Returns:
        无。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    if row(db, rid)["phase"] != name:
        db.execute("UPDATE runs SET phase=? WHERE run_id=?", (name, rid))
        emit(db, rid, "run.phase", {"phase": name})


def transition(db, rid, status, pending=None, resume=None, answer=""):
    """原子更新双层状态并在结束时冻结摘要。

    Args:
        db: 已开启事务的数据库连接。
        rid: 当前运行号。
        status: 目标状态。
        pending: 待处理动作标识。
        resume: 恢复意图。
        answer: 公开答复。
    Returns:
        无。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    run = row(db, rid)
    sid = run["session_id"]
    done = status in TERMINAL and not pending
    if done:
        phase(db, rid, "done")
        db.execute("UPDATE pending_user_inputs SET status='cancelled' WHERE run_id=? AND status='queued'", (rid,))
        db.execute("UPDATE session_messages SET status='delivered' WHERE run_id=? AND status='queued'", (rid,))
    elapsed = datetime.fromisoformat(now()) - datetime.fromisoformat(run["created_at"])
    db.execute("UPDATE runs SET status=?,pending_id=?,resume_json=?,elapsed=? WHERE run_id=?",
               (status, pending, json.dumps(resume) if resume else None, int(elapsed.total_seconds()*1000), rid))
    emit(db, rid, "run.status", dict(status=status, summary=answer))
    if not sid:
        return
    active = {} if done else {"active_run_id": rid}
    outer = {"queued": "running", "interrupted": "waiting_clarification"}.get(status, status)
    if done:
        outer = "idle" if status in ("completed", "cancelled") else "error"
        memory = json.loads(run["memory_json"])
        if answer:
            db.execute("INSERT INTO session_messages VALUES(?,?,?,?,?,'assistant',NULL,?,'delivered',?)",
                       (uid(), uid(), sid, run["turn_index"], rid, answer, now()))
        memory["历史"] = [*memory.get("历史", []), f"{run['goal'][:200]} → {answer[:300] or status}"][-6:]
        db.execute("UPDATE sessions SET session_memory_json=? WHERE session_id=?", (json.dumps(memory), sid))
        emit(db, rid, "memory.updated", memory)
        emit(db, None, "session.memory.updated", memory, sid=sid)
    db.execute("UPDATE sessions SET status=?,active_run_id=? WHERE session_id=?",
               (outer, active.get("active_run_id"), sid))
    emit(db, None, "session.status", dict(status=outer, **active), sid=sid)


def start(db, goal, kind, config, session=None, client=None):
    """在同一提交中创建轮次和首条消息，复制上一轮记忆。

    Args:
        db: 已开启事务的数据库连接。
        goal: 本轮目标。
        kind: 业务类型。
        config: 冻结运行配置。
        session: 会话投影或会话流标记。
        client: 客户端消息键。
    Returns:
        新运行号与用户消息。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    rid, ts = uid(), now()
    sid = session["session_id"] if session else None
    turn = session["turn_count"] + 1 if session else 1
    memory = session["session_memory_json"] if session else "{}"
    db.execute("""INSERT INTO runs VALUES(?,?,?,?,?,'evalops_v1',?,'plan','queued',?,0,0,?,?,
               'offline',?,NULL,NULL)""", (rid, sid, turn, kind, goal, json.dumps(config),
                                           json.dumps(usage()), ts, ts, memory))
    msg = None
    if sid:
        db.execute("UPDATE sessions SET turn_count=? WHERE session_id=?", (turn, sid))
        msg = message(db, row(db, rid), client, goal, "follow_up")
        emit(db, rid, "turn.started", dict(run_id=rid, turn_index=turn, user_message=msg, task_kind=kind))
    emit(db, rid, "run.created", dict(goal=goal, dataset="evalops_v1", task_kind=kind, config=config))
    transition(db, rid, "queued")
    return rid, msg


def message(db, run, client, content, mode, status="delivered"):
    """以客户端幂等键保存原始消息身份。

    Args:
        db: 已开启事务的数据库连接。
        run: 持久运行投影。
        client: 客户端消息键。
        content: 用户文本。
        mode: 消息模式。
        status: 目标状态。
    Returns:
        投递回执。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    db.execute("INSERT INTO session_messages VALUES(?,?,?,?,?,'user',?,?,?,?)",
               (uid(), client, run["session_id"], run["turn_index"], run["run_id"], mode, content, status, now()))
    return dict(db.execute("SELECT * FROM session_messages WHERE client_msg_id=?", (client,)).fetchone())


def send(db, sid, client, content, mode="follow_up", target=None, title=None):
    """串行认领新消息，审批期间自然语言只产生提示。

    Args:
        db: 已开启事务的数据库连接。
        sid: 会话标识。
        client: 客户端消息键。
        content: 用户文本。
        mode: 消息模式。
        target: 限定的运行号。
        title: 会话标题。
    Returns:
        消息回执和会话号。
    Raises:
        Fault: 重放内容不同或目标已变化。
    """
    prior = db.execute("SELECT * FROM session_messages WHERE client_msg_id=?", (client,)).fetchone()
    if prior:
        if ((sid and prior["session_id"] != sid) or prior["content"] != content or prior["mode"] != mode
                or (target and prior["run_id"] != target)):
            raise Fault()
        return dict(accepted=True, deduplicated=True, message=dict(prior), run_id=prior["run_id"]), prior["session_id"]
    if not sid:
        sid, ts = uid(), now()
        db.execute("INSERT INTO sessions VALUES(?,?,'evalops_v1',?,'idle',0,NULL,'{}',?,?,?,'offline')",
                   (sid, title or content[:60] or "新会话", "workspaces/" + sid, json.dumps(usage()), ts, ts))
        emit(db, None, "session.created", summary(row(db, sid, True)), sid=sid)
        if not content:
            return {}, sid
    session = row(db, sid, True)
    rid, state = session["active_run_id"], session["status"]
    if target and target != rid:
        raise Fault()
    if not rid and mode == "follow_up":
        kind = ("regression" if any(s in content.lower() for s in ("回归", "regression")) else
                "audit_revision" if any(s in content.lower() for s in ("审计", "修订", "audit")) else "attribution")
        rid, msg = start(db, content, kind, DEFAULT, session, client)
    elif state == "pending_approval":
        msg = message(db, row(db, rid), client, content, mode)
        emit(db, rid, "user.message", msg)
        emit(db, rid, "notice", dict(kind="approval_required", text="请通过审批卡片核对版本后操作。"))
    elif state == "running" and mode == "queue_steering":
        run = row(db, rid)
        msg = message(db, run, client, content, mode, "queued")
        db.execute("INSERT INTO pending_user_inputs VALUES(?,?,?,?,?,?,'queued',?,NULL,NULL)",
                   (msg["message_id"], client, sid, rid, run["turn_index"], content, msg["ts"]))
        emit(db, rid, "steering.queued", msg, source=msg["message_id"])
    elif state == "waiting_clarification" and mode == "clarification_reply":
        run = row(db, rid)
        card = get_card(db, run["pending_id"])
        if "clarification_id" not in card:
            raise Fault()
        msg = message(db, run, client, content, mode)
        emit(db, rid, "user.message", msg)
        resolve(db, run, dict(card, status="answered", answer=content), "answer", content)
    else:
        raise Fault()
    return dict(accepted=True, deduplicated=False, message=msg, run_id=rid), sid


def inject(db, rid, call):
    """仅在完整工具组结束后按入队顺序取走当前轮输入。

    Args:
        db: 已开启事务的数据库连接。
        rid: 当前运行号。
        call: 工具调用标识。
    Returns:
        待追加的人类文本列表。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    items = db.execute("SELECT * FROM pending_user_inputs WHERE run_id=? AND status='queued' ORDER BY rowid",
                       (rid,)).fetchall()
    for item in items:
        mid = item["input_id"]
        db.execute("UPDATE pending_user_inputs SET status='injected',injected_at=?,after_call_id=? WHERE input_id=?",
                   (now(), call, mid))
        db.execute("UPDATE session_messages SET status='injected' WHERE message_id=?", (mid,))
        emit(db, rid, "steering.injected", dict(message_id=mid, client_msg_id=item["client_msg_id"],
             run_id=rid, turn_index=item["turn_index"], after_call_id=call, content=item["content"]), source="in:" + mid)
    return [item["content"] for item in items]


def get_card(db, key):
    """读取已冻结的公开卡片，不返回审批服务的私有参数。

    Args:
        db: 已开启事务的数据库连接。
        key: 资源标识。
    Returns:
        审批或澄清卡。
    Raises:
        Fault: 卡片不存在。
    """
    result = db.execute("SELECT body FROM cards WHERE id=?", (key,)).fetchone()
    if not result:
        raise Fault(404, "卡片不存在")
    return json.loads(result[0])


def resolve(db, run, card, decision, answer=""):
    """持久化恢复意图，由工作线程调用原图严格分型的决策接口。

    Args:
        db: 已开启事务的数据库连接。
        run: 持久运行投影。
        card: 冻结的交互卡片。
        decision: 结构化决定。
        answer: 公开答复。
    Returns:
        无。
    Raises:
        sqlite3.Error: 数据库读写失败。
    """
    key, rid = run["pending_id"], run["run_id"]
    db.execute("UPDATE cards SET body=? WHERE id=?", (json.dumps(card), key))
    emit(db, rid, "clarification.resolved" if decision == "answer" else "approval.resolved", card)
    transition(db, rid, "queued", resume=dict(action_id=key, decision=decision, answer=answer))


def approve(db, key, data):
    """比较公开三元组并幂等认领，绝不从自然语言推断批准。

    Args:
        db: 已开启事务的数据库连接。
        key: 资源标识。
        data: 已校验的输入。
    Returns:
        决定后的审批卡。
    Raises:
        Fault: 版本冲突或过期。
    """
    card = get_card(db, key)
    if "approval_version" not in card:
        raise Fault(404, "审批不存在")
    if any(card[k] != data[k] for k in ("approval_version", "canonical_args_sha256", "idempotency_key")):
        raise Fault()
    action = data["decision"]
    status = "approved" if action == "approve" else "rejected"
    if card["status"] in (status, "consumed" if action == "approve" else status):
        return card
    run = row(db, card["run_id"])
    if card["status"] == "expired":
        return card
    if card["status"] == "pending" and db.execute(
            "SELECT expires_at FROM cards WHERE id=?", (key,)).fetchone()[0] <= time.time():
        card.update(status="expired")
        db.execute("UPDATE cards SET body=? WHERE id=?", (json.dumps(card), key))
        emit(db, run["run_id"], "approval.resolved", card)
        transition(db, run["run_id"], "interrupted", answer="审批已过期，请重新发起回归。")
        return card
    if run["pending_id"] != key or card["status"] != "pending":
        raise Fault()
    card.update(status=status, reason=data.get("reason") or "")
    resolve(db, run, card, action)
    return card
