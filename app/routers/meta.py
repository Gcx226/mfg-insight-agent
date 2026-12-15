"""元信息接口：健康检查 / 数据概览 / 重灌数据。"""

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Line, Product, ProductionRecord
from app.schemas import ReseedRequest, SummaryOut
from app.seed import generate_data

router = APIRouter(prefix="/api/v1", tags=["meta"])


@router.get("/summary", response_model=SummaryOut)
def summary(db: Session = Depends(get_db)) -> SummaryOut:
    """数据概览：给前端/调试/后续 Agent 的 schema 探索用。"""
    range_ = db.execute(
        select(func.min(ProductionRecord.record_date), func.max(ProductionRecord.record_date))
    ).one()
    lines = [
        {"code": c, "name": n, "workshop": w}
        for c, n, w in db.execute(select(Line.code, Line.name, Line.workshop))
    ]
    products = [
        {"code": c, "name": n}
        for c, n in db.execute(select(Product.code, Product.name))
    ]
    return SummaryOut(
        table_counts={
            "production_records": db.scalar(select(func.count(ProductionRecord.id))) or 0,
        },
        date_range={"min": range_[0], "max": range_[1]},
        lines=lines,
        products=products,
    )


@router.post("/admin/reseed")
def reseed(payload: ReseedRequest, db: Session = Depends(get_db)) -> dict:
    """重新生成模拟数据（开发用）。生产环境这类接口必须下掉或加鉴权。"""
    counts = generate_data(db, days=payload.days, seed=payload.seed)
    return {"status": "ok", "rows": counts}
