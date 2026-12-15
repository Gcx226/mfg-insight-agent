"""应用入口。

运行：uvicorn app.main:app --reload
文档：http://127.0.0.1:8000/docs
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from sqlalchemy import func, select

from app.config import DATA_DAYS, DATA_SEED
from app.db import SessionLocal, engine
from app.models import Base, ProductionRecord
from app.routers import ask, chats, meta, metrics, semantic
from app.seed import generate_data


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动时建表；开发库为空或数据过期则自动灌演示数据（生产环境不走这支）。

    数据过期判定：最新记录日期 < 今天。模拟数据是"快照式"的 ——
    如果几天前生成过，"现在的 WIP"这类时点查询会查到空集。
    演示场景下自动刷新到今天，保证时间敏感问法永远有数据。
    """
    Base.metadata.create_all(bind=engine)
    if not os.getenv("TESTING"):
        with SessionLocal() as db:
            latest = db.scalar(select(func.max(ProductionRecord.record_date)))
            if latest is None or latest < date.today():
                generate_data(db, days=DATA_DAYS, seed=DATA_SEED)
                db.commit()
    yield


app = FastAPI(
    title="Mfg Insight Agent",
    version="0.6.0",
    description="生产数据智能问答 Agent —— 口径语义层、Text2SQL、异常检测与可观测",
    lifespan=lifespan,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    """轻量 Web 前台：纯静态单文件，由 FastAPI 同源托管。"""
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")

app.include_router(meta.router)
app.include_router(metrics.router)
app.include_router(ask.router)
app.include_router(semantic.router)
app.include_router(chats.router)


@app.get("/health", tags=["ops"])
async def health() -> dict[str, str]:
    return {"status": "ok", "milestone": "M6"}
