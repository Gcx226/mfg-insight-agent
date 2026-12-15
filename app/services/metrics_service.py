"""指标查询服务层。

为什么抽这层：HTTP 路由和 Agent 管道（M2 起）必须算出同一个数。
查询逻辑只写一份 —— Agent 的 Text2SQL（M3）将来要对标的就是这里。
"""

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Line, Product, ProductionRecord, ReworkResult, WipSnapshot
from app.schemas import ProductionDailyRow, WipRow, YieldRow


def production_daily(
    db: Session,
    start: date | None = None,
    end: date | None = None,
    line: str | None = None,
) -> list[ProductionDailyRow]:
    stmt = (
        select(
            ProductionRecord.record_date,
            func.sum(ProductionRecord.input_qty),
            func.sum(ProductionRecord.qualified_qty),
            func.sum(ProductionRecord.rework_qty),
            func.sum(ProductionRecord.scrap_qty),
        )
        .group_by(ProductionRecord.record_date)
        .order_by(ProductionRecord.record_date)
    )
    if start:
        stmt = stmt.where(ProductionRecord.record_date >= start)
    if end:
        stmt = stmt.where(ProductionRecord.record_date <= end)
    if line:
        stmt = stmt.join(Line, ProductionRecord.line_id == Line.id).where(
            Line.code == line
        )

    return [
        ProductionDailyRow(
            date=d, input_qty=i or 0, qualified_qty=q or 0,
            rework_qty=r or 0, scrap_qty=s or 0,
        )
        for d, i, q, r, s in db.execute(stmt)
    ]


def yield_daily(
    db: Session,
    start: date | None = None,
    end: date | None = None,
    line: str | None = None,
) -> list[YieldRow]:
    """良率口径对比。注意 requalified 的 join：必须先按 lot_code 关联回批次，
    才能把返工合格数归到批次的生产日期上 —— M3 里模型最容易写错的 join。"""
    requalified_per_lot = (
        select(
            ReworkResult.lot_code,
            func.sum(ReworkResult.requalified_qty).label("requalified"),
        )
        .group_by(ReworkResult.lot_code)
        .subquery()
    )

    stmt = (
        select(
            ProductionRecord.record_date,
            func.sum(ProductionRecord.input_qty),
            func.sum(ProductionRecord.qualified_qty),
            func.sum(func.coalesce(requalified_per_lot.c.requalified, 0)),
        )
        .outerjoin(
            requalified_per_lot,
            requalified_per_lot.c.lot_code == ProductionRecord.lot_code,
        )
        .group_by(ProductionRecord.record_date)
        .order_by(ProductionRecord.record_date)
    )
    if start:
        stmt = stmt.where(ProductionRecord.record_date >= start)
    if end:
        stmt = stmt.where(ProductionRecord.record_date <= end)
    if line:
        stmt = stmt.join(Line, ProductionRecord.line_id == Line.id).where(
            Line.code == line
        )

    rows: list[YieldRow] = []
    for d, inp, qual, requ in db.execute(stmt):
        inp = inp or 0
        qual = qual or 0
        requ = requ or 0
        rows.append(
            YieldRow(
                date=d,
                input_qty=inp,
                qualified_qty=qual,
                requalified_qty=requ,
                fpy=round(qual / inp, 4) if inp else 0.0,
                yield_with_rework=round((qual + requ) / inp, 4) if inp else 0.0,
            )
        )
    return rows


def wip_rows(
    db: Session,
    start: date | None = None,
    end: date | None = None,
    line: str | None = None,
) -> list[WipRow]:
    stmt = (
        select(WipSnapshot.snap_date, Line.code, Product.code, WipSnapshot.wip_qty)
        .join(Line, WipSnapshot.line_id == Line.id)
        .join(Product, WipSnapshot.product_id == Product.id)
        .order_by(WipSnapshot.snap_date, Line.code)
    )
    if start:
        stmt = stmt.where(WipSnapshot.snap_date >= start)
    if end:
        stmt = stmt.where(WipSnapshot.snap_date <= end)
    if line:
        stmt = stmt.where(Line.code == line)

    return [
        WipRow(date=d, line=lc, product=pc, wip_qty=q)
        for d, lc, pc, q in db.execute(stmt).yield_per(500)
    ]
