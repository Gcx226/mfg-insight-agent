"""Text2SQL 核心测试：与手写查询对标 / 自纠错循环 / 降级。"""

from datetime import date, timedelta

import pytest

from app.agents.intent import AskIntent
from app.llm.provider import MockProvider
from app.services import metrics_service
from app.text2sql.executor import ParamError, build_params
from app.text2sql.generator import Text2SQLFailed, generate_and_execute

TODAY = date(2026, 12, 31)


class FlakySQLProvider(MockProvider):
    """前 N 次 SQL 生成返回坏 SQL，之后恢复正常 —— 模拟模型犯错后自纠错。"""

    def __init__(self, bad_sqls: list[str]):
        super().__init__()
        self.bad = list(bad_sqls)

    def chat_json(self, messages, *, model=None):
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        if "SQL 生成器" in system and self.bad:
            return {"sql": self.bad.pop(0)}
        return super().chat_json(messages, model=model)


@pytest.fixture()
def seeded_db(db_session):
    from app.seed import generate_data

    generate_data(db_session, days=30, seed=42, end_date=TODAY)
    db_session.commit()
    return db_session


YIELD_INTENT = AskIntent(
    metric="yield_with_rework",
    start=TODAY - timedelta(days=6),
    end=TODAY,
    line="L3",
)


def test_generated_sql_matches_handwritten_baseline(seeded_db, llm_mock):
    """对标测试：模型 SQL 与手写 service 查询，逐日数值必须一致。"""
    result = generate_and_execute(
        seeded_db, llm_mock, "L3 最近一周的良率", YIELD_INTENT, sleep=lambda s: None
    )
    assert result.attempts == 0

    baseline = metrics_service.yield_daily(
        seeded_db, YIELD_INTENT.start, YIELD_INTENT.end, "L3"
    )
    assert len(result.rows) == len(baseline)

    by_date = {r["date"]: r for r in result.rows}
    for b in baseline:
        got = by_date[b.date.isoformat()]
        assert got["input_qty"] == b.input_qty
        assert got["qualified_qty"] == b.qualified_qty
        assert got["requalified_qty"] == b.requalified_qty
        assert abs(got["fpy"] - b.fpy) < 1e-6
        assert abs(got["yield_with_rework"] - b.yield_with_rework) < 1e-6


def test_params_injected_from_intent_not_model(seeded_db, llm_mock):
    """参数值来自意图（代码注入），模型只写占位符。"""
    result = generate_and_execute(
        seeded_db, llm_mock, "L3 最近一周的良率", YIELD_INTENT, sleep=lambda s: None
    )
    assert result.params["line"] == "L3"
    assert result.params["start"] == YIELD_INTENT.start.isoformat()
    assert result.params["end"] == YIELD_INTENT.end.isoformat()


def test_guard_violation_triggers_self_correction(seeded_db):
    """第一轮给 DELETE（越权），回灌错误后第二轮给正确 SQL。"""
    provider = FlakySQLProvider(["DELETE FROM production_records"])
    result = generate_and_execute(
        seeded_db, provider, "L3 最近一周的良率", YIELD_INTENT, sleep=lambda s: None
    )
    assert result.attempts == 1
    assert result.rows


def test_execution_error_triggers_self_correction(seeded_db):
    """第一轮列名写错（幻觉列），回灌驱动报错后自纠错。"""
    provider = FlakySQLProvider(
        ["SELECT nonexistent_col FROM production_records"]
    )
    result = generate_and_execute(
        seeded_db, provider, "L3 最近一周的良率", YIELD_INTENT, sleep=lambda s: None
    )
    assert result.attempts == 1
    assert result.rows


def test_sql_limit_is_enforced_by_guard(seeded_db, llm_mock):
    result = generate_and_execute(
        seeded_db, llm_mock, "L3 最近一周的良率", YIELD_INTENT, sleep=lambda s: None
    )
    assert "LIMIT 200" in result.sql.upper()


def test_exhausted_retries_raise_for_fallback(seeded_db):
    """自纠错轮次用尽：Text2SQLFailed —— 上层降级到注册表的信号。"""
    provider = FlakySQLProvider(["DROP TABLE lines", "DROP TABLE lines", "DROP TABLE lines"])
    with pytest.raises(Text2SQLFailed):
        generate_and_execute(
            seeded_db, provider, "L3 最近一周的良率", YIELD_INTENT, sleep=lambda s: None
        )


def test_build_params_rejects_unknown_placeholder():
    sql = "SELECT * FROM production_records WHERE lot_code = :lot"
    with pytest.raises(ParamError, match="不允许的参数"):
        build_params(sql, YIELD_INTENT)


def test_build_params_rejects_missing_value():
    intent = AskIntent(metric="wip", start=None, end=None)
    sql = "SELECT * FROM wip_snapshots WHERE snap_date BETWEEN :start AND :end"
    with pytest.raises(ParamError, match="没有"):
        build_params(sql, intent)


class EmptySQLProvider(MockProvider):
    """SQL 永远返回空字段 —— 模型没给 sql 的脏输出。"""

    def chat_json(self, messages, *, model=None):
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        if "SQL 生成器" in system:
            return {"sql": ""}
        return super().chat_json(messages, model=model)


def test_empty_sql_output_counts_as_failure(seeded_db):
    """模型没给 sql 字段：算一轮失败进自纠错。"""
    provider = EmptySQLProvider()
    with pytest.raises(Text2SQLFailed):
        generate_and_execute(
            seeded_db,
            provider,
            "L3 最近一周的良率",
            YIELD_INTENT,
            max_fix_rounds=1,
            sleep=lambda s: None,
        )
