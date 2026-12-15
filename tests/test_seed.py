"""数据生成器测试：确定性、恒等式、口径陷阱、异常注入。"""

from datetime import date, timedelta

from sqlalchemy import select

from app.models import (
    Line,
    ProductionRecord,
    ReworkResult,
    WipSnapshot,
)
from app.seed import ANOMALY_LINE, generate_data


def _seed(db, days=10, seed=42, end=None):
    end = end or date(2026, 12, 31)
    return generate_data(db, days=days, seed=seed, end_date=end)


def test_generator_is_deterministic(db_session):
    """固定 seed 两次生成 => 数字完全一致（回归测试的地基）。"""
    a = _seed(db_session)
    b = _seed(db_session)
    assert a == b


def test_identity_qualified_plus_rework_plus_scrap_equals_input(db_session):
    """批次恒等式：合格 + 返工 + 报废 == 投入。"""
    _seed(db_session, days=5)
    for rec in db_session.scalars(select(ProductionRecord)):
        assert (
            rec.qualified_qty + rec.rework_qty + rec.scrap_qty == rec.input_qty
        ), f"lot {rec.lot_code} 违反恒等式"


def test_rework_results_reference_existing_lots(db_session):
    """口径陷阱数据完整性：每条返工回流都能关联回一个批次。"""
    _seed(db_session, days=5)
    lots = {
        lot for (lot,) in db_session.execute(select(ProductionRecord.lot_code))
    }
    for lot_code in db_session.scalars(select(ReworkResult.lot_code)):
        assert lot_code in lots


def test_yield_calibers_actually_differ(db_session):
    """存在返工回流时，两种良率口径必须拉开差距 —— 陷阱生效。"""
    _seed(db_session, days=5)
    total_input = sum(
        r.input_qty for r in db_session.scalars(select(ProductionRecord))
    )
    total_qualified = sum(
        r.qualified_qty for r in db_session.scalars(select(ProductionRecord))
    )
    total_requalified = sum(
        q for (q,) in db_session.execute(select(ReworkResult.requalified_qty))
    )
    assert total_requalified > 0  # 有返工回流
    fpy = total_qualified / total_input
    with_rework = (total_qualified + total_requalified) / total_input
    assert with_rework > fpy + 0.01  # 差距肉眼可见


def test_anomaly_injected_on_target_line(db_session):
    """L3 最近 14 天报废率显著高于正常 —— 给 M5 预警留真异常。"""
    end = date(2026, 12, 31)
    _seed(db_session, days=40, end=end)
    anomaly_start = end - timedelta(days=14)

    def scrap_rate(line_code: str, since: date, until: date) -> float:
        stmt = select(ProductionRecord).join(
            Line, ProductionRecord.line_id == Line.id
        ).where(
            Line.code == line_code,
            ProductionRecord.record_date >= since,
            ProductionRecord.record_date <= until,
        )
        recs = list(db_session.scalars(stmt))
        return sum(r.scrap_qty for r in recs) / sum(r.input_qty for r in recs)

    normal_l3 = scrap_rate(ANOMALY_LINE, end - timedelta(days=39), anomaly_start - timedelta(days=1))
    anomaly_l3 = scrap_rate(ANOMALY_LINE, anomaly_start, end)
    assert anomaly_l3 > normal_l3 * 2  # 劣化至少翻倍


def test_wip_one_snapshot_per_line_per_day(db_session):
    """WIP 快照唯一性：每线每天一条。"""
    _seed(db_session, days=5)
    rows = list(db_session.scalars(select(WipSnapshot)))
    keys = [(r.snap_date, r.line_id) for r in rows]
    assert len(keys) == len(set(keys))
