"""SQL 生成后的确定性检查：过滤条件完整性 + 输出列契约 + 今天日期提示。"""

from datetime import date

import pytest

from app.agents.intent import AskIntent, build_messages
from app.llm.provider import MockProvider
from app.text2sql.generator import (
    Text2SQLFailed,
    check_scope,
    generate_and_execute,
    missing_columns,
)
from tests.test_text2sql import seeded_db  # noqa: F401  复用已灌数据的 fixture


class ScriptedSQLProvider(MockProvider):
    """按顺序返回预设 SQL，模拟模型"先漏条件、被纠正后补上"的过程。"""

    def __init__(self, scripts: list[str]):
        super().__init__()
        self._scripts = list(scripts)
        self.seen_feedback: list[str] = []

    def chat_json(self, messages, *, model=None):
        if "上一轮 SQL 失败" in messages[-1]["content"]:
            self.seen_feedback.append(messages[-1]["content"])
        return {"sql": self._scripts.pop(0)}


def test_scope_check_catches_missing_line_filter():
    intent = AskIntent(metric="fpy", line="L3", start=date(2026, 12, 1), end=date(2026, 12, 7))

    no_filter = "SELECT p.record_date AS d FROM production_records p WHERE p.record_date BETWEEN :start AND :end"
    assert check_scope(no_filter, intent) is not None
    assert "L3" in check_scope(no_filter, intent)

    with_filter = no_filter + " AND l.code = :line"
    assert check_scope(with_filter, intent) is None


def test_scope_check_ignores_line_when_all_lines():
    """全部产线时意图 line 为空，不应要求产线条件。"""
    intent = AskIntent(metric="fpy", all_lines=True)
    sql = "SELECT SUM(p.input_qty) AS input_qty FROM production_records p"
    assert check_scope(sql, intent) is None


def test_model_dropping_line_filter_is_corrected_then_accepted(seeded_db):
    """真实评测中的偶发问题：模型第一次丢了产线条件 -> 回灌纠正 -> 第二次补上。"""
    intent = AskIntent(metric="production", line="L2", start=date(2026, 12, 1), end=date(2026, 12, 7))
    good = (
        "SELECT p.record_date AS date, SUM(p.input_qty) AS input_qty, "
        "SUM(p.qualified_qty) AS qualified_qty, SUM(p.scrap_qty) AS scrap_qty "
        "FROM production_records p JOIN lines l ON p.line_id = l.id "
        "WHERE l.code = :line AND p.record_date BETWEEN :start AND :end "
        "GROUP BY p.record_date ORDER BY p.record_date"
    )
    bad = good.replace("l.code = :line AND ", "")
    provider = ScriptedSQLProvider([bad, good])

    result = generate_and_execute(seeded_db, provider, "L2 的产量", intent, sleep=lambda s: None)

    assert result.attempts == 1  # 第一轮被拦下，第二轮通过
    assert provider.seen_feedback and ":line" in provider.seen_feedback[0]
    assert result.params["line"] == "L2"
    assert result.rows  # 确实查到了数据


def test_scope_check_never_gives_up_silently(seeded_db):
    """模型始终不加产线条件：用尽轮次后抛错，由上层降级，而不是放行错误的范围。"""
    intent = AskIntent(metric="production", line="L2")
    bad = (
        "SELECT SUM(p.input_qty) AS input_qty FROM production_records p "
        "WHERE p.record_date BETWEEN :start AND :end"
    )
    intent.start, intent.end = date(2026, 12, 1), date(2026, 12, 7)
    provider = ScriptedSQLProvider([bad, bad, bad])

    with pytest.raises(Text2SQLFailed, match="产线"):
        generate_and_execute(seeded_db, provider, "L2 的产量", intent, sleep=lambda s: None)


def test_missing_columns_reports_absent_aliases():
    rows = [{"date": "2026-12-01", "input_qty": 100}]
    assert missing_columns(rows, "production") == ["qualified_qty", "scrap_qty"]
    assert missing_columns(rows, "wip") == ["wip_qty"]
    assert missing_columns([], "production") == []
    assert missing_columns(rows, "unknown_metric") == []


def test_missing_required_column_triggers_self_correction(seeded_db):
    """真实评测中的产量类失败：SQL 正确但没输出合格数列。"""
    intent = AskIntent(
        metric="production", line="L2", start=date(2026, 12, 1), end=date(2026, 12, 7)
    )
    incomplete = (
        "SELECT p.record_date AS date, SUM(p.input_qty) AS input_qty "
        "FROM production_records p JOIN lines l ON p.line_id = l.id "
        "WHERE l.code = :line AND p.record_date BETWEEN :start AND :end "
        "GROUP BY p.record_date ORDER BY p.record_date"
    )
    complete = (
        "SELECT p.record_date AS date, SUM(p.input_qty) AS input_qty, "
        "SUM(p.qualified_qty) AS qualified_qty, SUM(p.scrap_qty) AS scrap_qty "
        "FROM production_records p JOIN lines l ON p.line_id = l.id "
        "WHERE l.code = :line AND p.record_date BETWEEN :start AND :end "
        "GROUP BY p.record_date ORDER BY p.record_date"
    )
    provider = ScriptedSQLProvider([incomplete, complete])

    result = generate_and_execute(seeded_db, provider, "L2 的产量", intent, sleep=lambda s: None)

    assert result.attempts == 1
    assert "qualified_qty" in result.rows[0]
    assert provider.seen_feedback and "qualified_qty" in provider.seen_feedback[0]


def test_intent_prompt_tells_model_todays_date():
    messages = build_messages("12 月 5 号的产量", today=date(2026, 12, 31))
    user = messages[-1]["content"]
    assert "2026-12-31" in user
    assert user.split("\n")[-1] == "12 月 5 号的产量"  # 问题仍在最后一行

    without_today = build_messages("12 月 5 号的产量")[-1]["content"]
    assert without_today == "12 月 5 号的产量"


def test_intent_prompt_mentions_last_month_and_explicit_ranges():
    from app.agents.intent import INTENT_SYSTEM_PROMPT

    assert "上个月" in INTENT_SYSTEM_PROMPT
    assert "2020年初" in INTENT_SYSTEM_PROMPT
