"""M5 测试：异常检测器（查出 L3 注入的真异常）/ 异常叙述 / 对话记忆。"""

from datetime import date, timedelta

import pytest

from app.agents.history import append_history
from app.llm.provider import MockProvider
from app.seed import generate_data
from app.services.anomaly_service import detect_scrap_anomalies, narrate_anomalies

TODAY = date(2026, 12, 31)


@pytest.fixture()
def seeded(db_session):
    generate_data(db_session, days=40, seed=42, end_date=TODAY)
    db_session.commit()
    return db_session


def test_detects_injected_anomaly_exactly(seeded):
    """埋了 14 天的 L3 真异常必须被完整查出，且不能误报其他产线。"""
    anomalies = detect_scrap_anomalies(seeded)
    assert anomalies, "必须能查出注入的异常"
    assert all(a["line"] == "L3" for a in anomalies)  # 无误报
    anomaly_start = (TODAY - timedelta(days=13)).isoformat()
    assert all(a["date"] >= anomaly_start for a in anomalies)  # 日期范围正确
    assert len(anomalies) == 14  # 14 天全查出，一天不漏


def test_detect_with_line_filter_no_false_positive(seeded):
    assert detect_scrap_anomalies(seeded, line="L1") == []


def test_baseline_resists_anomaly_contamination(seeded):
    """稳健统计（中位数/MAD）：14 天异常污染不了基线。"""
    a = detect_scrap_anomalies(seeded)[0]
    assert a["baseline_rate"] < 0.05  # 基线仍在正常水平（1~3%）
    assert a["scrap_rate"] > 0.05     # 异常日 8%+
    assert a["methods"]  # 命中口径可解释


def test_narrate_anomalies_deterministic(seeded):
    anomalies = detect_scrap_anomalies(seeded)
    text = narrate_anomalies(anomalies, "全部产线，全时间范围")
    assert "14" in text and "L3" in text
    assert "建议" in text


def test_narrate_no_anomalies():
    assert "没有检测到异常" in narrate_anomalies([], "任意范围")


# ---- 对话记忆 ----

def test_history_grows_under_window():
    provider = MockProvider()
    updated = append_history(provider, [{"q": 1}], "q2", "a2")  # type: ignore[arg-type]
    assert len(updated) == 2


def test_history_compresses_over_window():
    """超过 5 轮 -> 最旧条目 LLM 摘要 + 保留最近 3 轮。"""
    provider = MockProvider()
    history = [{"question": f"q{i}", "answer": f"a{i}"} for i in range(6)]
    updated = append_history(provider, history, "q_new", "a_new")
    assert len(updated) == 4  # [摘要] + 最近 3
    assert updated[0]["answer"].startswith("[摘要]")
    assert "Mock 摘要" in updated[0]["answer"]
    assert updated[-1]["question"] == "q_new"
