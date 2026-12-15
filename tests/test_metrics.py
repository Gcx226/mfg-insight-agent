"""指标接口测试：数值正确性 + 过滤 + 口径对比。"""

from datetime import date

from fastapi import status


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["milestone"] == "M6"


def test_summary_shape(client):
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    resp = client.get("/api/v1/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["table_counts"]["production_records"] > 0
    assert len(body["lines"]) == 4
    assert len(body["products"]) == 10
    assert body["date_range"]["min"] is not None


def test_production_daily_sums_match_python(client, db_session):
    """接口聚合结果 == Python 手工求和（对照组思维）。"""
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    rows = client.get("/api/v1/metrics/production/daily").json()

    # 用同样的生成种子在测试库直接算期望值
    from app.models import ProductionRecord
    from sqlalchemy import select
    expected: dict[str, int] = {}
    for rec in db_session.scalars(select(ProductionRecord)):
        key = str(rec.record_date)
        expected.setdefault(key, 0)
        expected[key] += rec.input_qty

    assert {r["date"] for r in rows} == set(expected.keys())
    for row in rows:
        assert row["input_qty"] == expected[row["date"]]


def test_production_daily_filter_by_line(client):
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    all_rows = client.get("/api/v1/metrics/production/daily").json()
    l3_rows = client.get(
        "/api/v1/metrics/production/daily", params={"line": "L3"}
    ).json()
    # L3 只是其中一条产线：数量相同（都是天数），但数值更小
    assert len(all_rows) == len(l3_rows)
    assert sum(r["input_qty"] for r in l3_rows) < sum(
        r["input_qty"] for r in all_rows
    )


def test_yield_two_calibers_differ(client):
    """灵魂接口：同一天，含返工良率 > 直通率。"""
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    rows = client.get("/api/v1/metrics/quality/yield").json()
    assert rows, "应该有数据"
    differing = [r for r in rows if r["yield_with_rework"] > r["fpy"] + 0.001]
    assert differing, "至少有一天两种口径出现可见差异（口径陷阱生效）"
    for r in rows:
        # 两条口径都必须落在 [0, 1]
        assert 0.0 <= r["fpy"] <= 1.0
        assert 0.0 <= r["yield_with_rework"] <= 1.0


def test_wip_returns_snapshots(client):
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    resp = client.get("/api/v1/metrics/wip")
    assert resp.status_code == 200
    rows = resp.json()
    assert rows, "应该有 WIP 快照"
    assert all("wip_qty" in r for r in rows)
    # 5 天 * 4 线 = 20 条
    assert len(rows) == 20


def test_reseed_is_idempotent(client):
    """同参数重灌两次 => 行数一致（确定性对外可见）。"""
    a = client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42}).json()
    b = client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42}).json()
    assert a["rows"] == b["rows"]


def test_reseed_rejects_bad_params(client):
    resp = client.post("/api/v1/admin/reseed", json={"days": 0, "seed": 42})
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
