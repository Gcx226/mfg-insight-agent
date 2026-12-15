"""意图层测试：抽取 / 多轮合并 / preset 日期解析。"""

from datetime import date

import pytest

from app.agents.intent import (
    AskIntent,
    extract_intent,
    merge_intent,
    resolve_dates,
)
from app.llm.provider import LLMError, MockProvider

TODAY = date(2026, 12, 3)


class FlakyProvider(MockProvider):
    """前 N 次抛错，之后正常 —— 模拟网络抖动。"""

    def __init__(self, fail_times: int, canned: dict[str, dict] | None = None):
        super().__init__(canned)
        self.fail_times = fail_times

    def chat_json(self, messages):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise LLMError("connection reset")
        return super().chat_json(messages)


def test_extract_intent_from_canned_question():
    mock = MockProvider()
    intent = extract_intent(mock, "L3 最近一周的良率", sleep=lambda s: None)
    assert intent.metric == "yield_with_rework"
    assert intent.line == "L3"
    assert intent.preset == "last_7_days"


def test_extract_intent_unknown_question():
    intent = extract_intent(MockProvider(), "今天天气怎么样", sleep=lambda s: None)
    assert intent.metric == "unknown"


def test_extract_intent_retries_on_transient_errors():
    provider = FlakyProvider(fail_times=2)
    intent = extract_intent(
        provider, "L3 最近一周的良率", retries=3, sleep=lambda s: None
    )
    assert intent.metric == "yield_with_rework"


def test_merge_intent_inherits_context():
    """追问「按产线分呢」：line/日期/指标全部继承上一轮。"""
    previous = AskIntent(
        metric="yield_with_rework", start=date(2026, 11, 27),
        end=date(2026, 12, 3), line="L3", group_by="date",
    )
    current = AskIntent(metric="yield_with_rework", group_by="line")
    merged = merge_intent(current, previous)
    assert merged.line == "L3"
    assert merged.start == date(2026, 11, 27)
    assert merged.group_by == "line"  # 本轮有值则覆盖


def test_merge_intent_metric_inherited():
    current = AskIntent(metric="unknown", group_by="line")
    previous = AskIntent(metric="wip", line="L1")
    assert merge_intent(current, previous).metric == "wip"


def test_merge_intent_preset_resets_window():
    """本轮给了新 preset（"那上周呢"）→ 不继承旧日期，整体换窗口。"""
    previous = AskIntent(
        metric="production", start=date(2026, 11, 27), end=date(2026, 12, 3)
    )
    current = AskIntent(metric="production", preset="last_7_days")
    merged = merge_intent(current, previous)
    assert merged.preset == "last_7_days"
    assert merged.start is None  # 旧窗口被丢弃


def test_resolve_dates_last_7_days():
    intent = AskIntent(metric="wip", preset="last_7_days")
    resolved = resolve_dates(intent, TODAY)
    assert resolved.start == date(2026, 11, 27)
    assert resolved.end == date(2026, 12, 3)
    assert resolved.preset is None


def test_resolve_dates_yesterday():
    intent = AskIntent(metric="production", preset="yesterday")
    resolved = resolve_dates(intent, TODAY)
    assert resolved.start == resolved.end == date(2026, 12, 2)


def test_resolve_dates_invalid_preset_raises():
    intent = AskIntent(metric="wip", preset="last_quarter")
    with pytest.raises(LLMError):
        resolve_dates(intent, TODAY)
