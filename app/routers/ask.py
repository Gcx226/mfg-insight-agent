"""/ask —— SSE 流式问答端点。

为什么 SSE 而不是 WebSocket：
- 单向推送（服务端 -> 客户端）就够了，SSE 是纯 HTTP，无需协议升级
- 经过代理/网关的行为可预测（八股：长连接经过 Nginx 要关 buffering）
- 客户端断开时生成器会被取消，服务端能感知（M3 用它做取消传递）
"""

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agents.pipeline import stream_answer
from app.db import get_db
from app.llm.provider import get_llm
from app.session import get_session_store

router = APIRouter(prefix="/api/v1", tags=["agent"])


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500, examples=["L3 最近一周的良率"])
    session_id: str | None = Field(
        default=None, description="不传则新建；追问时带上上一轮返回的 session_id"
    )


@router.post("/ask")
def ask(
    payload: AskRequest,
    db: Session = Depends(get_db),
    llm=Depends(get_llm),
    sessions=Depends(get_session_store),
) -> StreamingResponse:
    return StreamingResponse(
        stream_answer(db, llm, sessions, payload.question, payload.session_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # 告诉 Nginx 别缓冲 SSE
        },
    )
