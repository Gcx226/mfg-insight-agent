"""对话持久化服务：消息落库 + 重启后的会话状态恢复。

分工（和 SessionStore 的关系）：
- SessionStore：热缓存（内存 + TTL），命中快
- 本模块：冷恢复 —— 服务重启后内存丢了，从 chat_messages 表重建
  ① 上一轮意图（intent merge 不断）
  ② 最近几轮问答（叙述上下文不断）
"""

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.history import MAX_HISTORY
from app.agents.intent import AskIntent
from app.models import ChatMessage


def record_message(
    db: Session,
    session_id: str,
    role: str,
    content: str,
    merged: dict | None = None,
) -> ChatMessage:
    """写一条消息。merged 为该轮合并后的意图（assistant 消息携带，供冷恢复）。"""
    msg = ChatMessage(
        session_id=session_id,
        role=role,
        content=content,
        # default=str：意图里的 date 转 ISO 字符串；读回时 pydantic 自动还原
        intent_json=(
            json.dumps(merged, ensure_ascii=False, default=str) if merged else None
        ),
        metric=(merged or {}).get("metric"),
    )
    db.add(msg)
    db.flush()  # 立刻拿 id/created_at，不等事务提交
    return msg


def load_session_state(
    db: Session, session_id: str
) -> tuple[AskIntent | None, list[dict]]:
    """冷恢复：返回 (上一轮意图, 最近问答历史)。没有记录返回 (None, [])。"""
    messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id)
    ).all()
    if not messages:
        return None, []

    previous: AskIntent | None = None
    for msg in reversed(messages):
        if msg.intent_json:
            try:
                previous = AskIntent.model_validate(json.loads(msg.intent_json))
            except Exception:
                continue
            break

    history: list[dict] = []
    pending_question: str | None = None
    for msg in messages:
        if msg.role == "user":
            pending_question = msg.content
        elif msg.role == "assistant" and pending_question is not None:
            history.append({"question": pending_question, "answer": msg.content})
            pending_question = None
    return previous, history[-MAX_HISTORY:]


def list_sessions(db: Session, limit: int = 30) -> list[dict]:
    """历史会话列表：按最近活跃倒序。标题取该会话第一个问题。"""
    groups = db.execute(
        select(
            ChatMessage.session_id,
            func.count(ChatMessage.id).label("msg_count"),
            func.max(ChatMessage.id).label("last_id"),
        )
        .group_by(ChatMessage.session_id)
        .order_by(func.max(ChatMessage.id).desc())
        .limit(limit)
    ).all()
    if not groups:
        return []

    sids = [g.session_id for g in groups]
    messages = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.session_id.in_(sids))
        .order_by(ChatMessage.id)
    ).all()
    by_sid: dict[str, list[ChatMessage]] = {}
    for msg in messages:
        by_sid.setdefault(msg.session_id, []).append(msg)

    sessions = []
    for g in groups:
        msgs = by_sid.get(g.session_id, [])
        first_user = next((m for m in msgs if m.role == "user"), None)
        last = msgs[-1] if msgs else None
        title = (first_user.content if first_user else "(空会话)").strip()
        sessions.append(
            {
                "session_id": g.session_id,
                "title": title[:42] + ("…" if len(title) > 42 else ""),
                "message_count": g.msg_count,
                "metric": last.metric if last else None,
                "last_time": last.created_at.isoformat() if last else None,
            }
        )
    return sessions


def session_messages(db: Session, session_id: str) -> list[dict]:
    msgs = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id)
    ).all()
    return [
        {
            "role": m.role,
            "content": m.content,
            "metric": m.metric,
            "created_at": m.created_at.isoformat(),
        }
        for m in msgs
    ]
