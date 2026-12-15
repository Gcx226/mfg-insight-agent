"""指标查询 HTTP 接口（薄路由层：参数校验 + 调 service）。

M2 起查询逻辑在 app/services/metrics_service.py —— Agent 管道与 HTTP 共用一份。
"""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import ProductionDailyRow, WipRow, YieldRow
from app.services import metrics_service

router = APIRouter(prefix="/api/v1/metrics", tags=["metrics"])


@router.get("/production/daily", response_model=list[ProductionDailyRow])
def production_daily(
    db: Session = Depends(get_db),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    line: str | None = Query(default=None, description="产线编码，如 L3"),
) -> list[ProductionDailyRow]:
    return metrics_service.production_daily(db, start, end, line)


@router.get("/quality/yield", response_model=list[YieldRow])
def quality_yield(
    db: Session = Depends(get_db),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    line: str | None = Query(default=None),
) -> list[YieldRow]:
    """良率口径对比：FPY 与含返工并排返回（语义层价值的具象化）。"""
    return metrics_service.yield_daily(db, start, end, line)


@router.get("/wip", response_model=list[WipRow])
def wip(
    db: Session = Depends(get_db),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    line: str | None = Query(default=None),
) -> list[WipRow]:
    """在制品快照查询。WIP 是存量：只查快照表，不做累计。"""
    return metrics_service.wip_rows(db, start, end, line)
