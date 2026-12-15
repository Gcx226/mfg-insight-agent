"""会话存储：多轮追问的上下文（内存版 + TTL）。

设计说明：
- M2 只存"上一轮已解析的意图"，不存原始对话历史 —— 便宜且稳定。
  原始历史 + 向量记忆是 M5 之后的事（分层记忆）
- TTL 30 分钟：会话不是永久数据，过期即忘
- 线程安全：FastAPI 同步路由跑在线程池，读写必须加锁（八股点：线程安全容器）
- 生产环境换成 Redis：接口不变（get/put），这正是存储抽象的意义
"""

import threading
import time
from typing import Any

from app import config


class SessionStore:
    def __init__(self, ttl_seconds: int | None = None):
        self.ttl = ttl_seconds if ttl_seconds is not None else config.SESSION_TTL_SECONDS
        self._data: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str | None) -> dict[str, Any] | None:
        if not session_id:
            return None
        with self._lock:
            self._evict_expired()
            return self._data.get(session_id)

    def put(self, session_id: str, **state: Any) -> None:
        with self._lock:
            self._evict_expired()
            entry = self._data.setdefault(session_id, {})
            entry.update(state)
            entry["_updated"] = time.monotonic()

    def _evict_expired(self) -> None:
        now = time.monotonic()
        expired = [
            sid for sid, entry in self._data.items()
            if now - entry.get("_updated", 0) > self.ttl
        ]
        for sid in expired:
            del self._data[sid]

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


_store: SessionStore | None = None


def get_session_store() -> SessionStore:
    """FastAPI 依赖：进程内单例。测试用 dependency_overrides 换新实例。"""
    global _store
    if _store is None:
        _store = SessionStore()
    return _store
