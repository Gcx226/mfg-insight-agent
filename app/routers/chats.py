"""历史会话接口：会话列表 + 单会话消息（前端恢复/继续聊）。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import chat_service

router = APIRouter(prefix="/api/v1/sessions", tags=["chat"])


@router.get("")
def list_sessions(db: Session = Depends(get_db)) -> dict:
    """最近活跃的会话列表（标题 = 第一个问题）。"""
    return {"sessions": chat_service.list_sessions(db)}


@router.get("/{session_id}/messages")
def get_messages(session_id: str, db: Session = Depends(get_db)) -> dict:
    messages = chat_service.session_messages(db, session_id)
    if not messages:
        raise HTTPException(status_code=404, detail="会话不存在或没有任何消息")
    return {"session_id": session_id, "messages": messages}
