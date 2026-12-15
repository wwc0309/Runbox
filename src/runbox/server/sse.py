"""以 SQLite 为真源，内存通知仅缩短 SSE 可见延迟。"""

import asyncio
import json
from threading import Lock

from runbox.storage.events import TERMINAL, Fault, events, row


class Bus:
    """维护每个订阅的独立唤醒位，允许工作线程跨线程通知。"""

    def __init__(self):
        """建立空订阅表。

        Args:
            无。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.lock = Lock()
        self.listeners = {}
        self.generation = 0
        self.closed = False

    def notify(self):
        """在提交后递增代数并唤醒等待者。

        Args:
            无。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        with self.lock:
            self.generation += 1
            for flag, loop in self.listeners.items():
                if not loop.is_closed():
                    loop.call_soon_threadsafe(flag.set)

    def close(self):
        """通知所有会话流结束。

        Args:
            无。
        Returns:
            无。
        Raises:
            无主动异常。
        """
        self.closed = True
        self.notify()


def validate_cursor(db, key, session, cursor):
    """只检查序号上界，历史载荷留到订阅登记后再读。

    Args:
        db: 已开启事务的数据库连接。
        key: 资源标识。
        session: 会话投影或会话流标记。
        cursor: 已确认的事件序号。
    Returns:
        无。
    Raises:
        Fault: 游标越界。
    """
    sql = ("SELECT max(session_seq) FROM session_events WHERE session_id=?" if session
           else "SELECT max(seq) FROM run_events WHERE run_id=?")
    if cursor > (db.execute(sql, (key,)).fetchone()[0] or 0):
        raise Fault(400, "游标超出范围", "请重读快照")


def read_batch(store, key, session, cursor):
    """在一个短读中同时确认终态和游标，避免终态先于尾帧。

    Args:
        store: 宿主存储。
        key: 资源标识。
        session: 会话投影或会话流标记。
        cursor: 已确认的事件序号。
    Returns:
        事件批次和结束标记。
    Raises:
        Fault: 资源缺失或游标越界。
    """
    with store.open() as db:
        item = row(db, key, session)
        validate_cursor(db, key, session, cursor)
        done = not session and item["status"] in TERMINAL and not item["pending_id"]
        return events(db, key, session, cursor, 64), done


async def frames(store, bus, key, session, cursor, timeout=1.0):
    """先登记后补发，通知丢失时重读再决定是否发心跳。

    Args:
        store: 宿主存储。
        bus: 事件通知总线。
        key: 资源标识。
        session: 会话投影或会话流标记。
        cursor: 已确认的事件序号。
        timeout: 等待秒数。
    Returns:
        标准具名 SSE 帧。
    Raises:
        Fault: 数据源不可读。
    """
    flag = asyncio.Event()
    with bus.lock:
        bus.listeners[flag] = asyncio.get_running_loop()
    expired = False
    try:
        while not bus.closed:
            flag.clear()
            generation = bus.generation
            batch, done = await asyncio.to_thread(read_batch, store, key, session, cursor)
            if batch:
                for event in batch:
                    cursor = event["seq"]
                    yield f"id: {cursor}\nevent: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                expired = False
                continue
            if done:
                yield "event: end\ndata: {}\n\n"
                return
            if generation != bus.generation:
                continue
            if expired:
                yield ": keepalive\n\n"
            try:
                await asyncio.wait_for(flag.wait(), timeout)
                expired = False
            except TimeoutError:
                expired = True
    finally:
        with bus.lock:
            bus.listeners.pop(flag, None)
