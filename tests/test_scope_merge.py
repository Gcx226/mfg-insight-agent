"""多轮范围切换：L3 -> 全部产线 -> 再聚焦。

背景（真实翻车场景）：合并规则原为"本轮 line 为空就继承上一轮"，
而"全部产线"也表现为 line 为空，于是 "L3 良率 -> 全部产线良率" 仍然过滤 L3。
修复：显式 all_lines 信号 —— 它表示"清除产线过滤"，与"没提产线"区分开。
"""

from app.agents.intent import AskIntent, merge_intent, validate_intent
from app.llm.provider import build_rule_sql
from tests.test_ask_sse import _ask


def _sql_filter(client, question, sid):
    events = _ask(client, question, session_id=sid)
    payload = dict(events)
    sql = (payload.get("sql") or {}).get("sql", "")
    params = (payload.get("sql") or {}).get("params", {})
    return payload["intent"], sql, params


def test_demo_scenario_l3_then_all_lines(client):
    """现场演示脚本：L3 良率 -> 全部产线良率，必须不再过滤 L3。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})

    first = _ask(client, "L3 最近一周的良率")
    sid = dict(first)["session"]["session_id"]
    assert dict(first)["intent"]["line"] == "L3"  # 前置：第一轮确实过滤 L3
    assert dict(first)["sql"]["params"]["line"] == "L3"

    intent, sql, params = _sql_filter(client, "全部产线的良率", sid)

    # 合并结果：产线过滤被清除，指标与时间窗口继续继承
    assert intent["line"] is None
    assert intent["all_lines"] is True
    assert intent["metric"] == "yield_with_rework"
    assert intent["start"] == dict(first)["intent"]["start"]

    # 生成的 SQL 不再带产线条件，参数里也没有 line
    assert "line" not in params
    assert ":line" not in sql


def test_scope_stays_all_lines_on_followup(client):
    """扩大到全部产线后，普通追问不应又缩回 L3。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    first = _ask(client, "L3 最近一周的良率")
    sid = dict(first)["session"]["session_id"]

    _ask(client, "全部产线的良率", session_id=sid)
    third = _ask(client, "按产线分呢", session_id=sid)
    intent = dict(third)["intent"]
    assert intent["line"] is None
    assert intent["group_by"] == "line"
    assert "line" not in dict(third)["sql"]["params"]


def test_narrow_back_to_a_line_after_all_lines(client):
    """全部产线之后再点名 L2：应切换到 L2。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    first = _ask(client, "L3 最近一周的良率")
    sid = dict(first)["session"]["session_id"]

    _ask(client, "全部产线的良率", session_id=sid)
    intent, _, params = _sql_filter(client, "L2 最近一周的产量", sid)
    assert intent["line"] == "L2"
    assert params["line"] == "L2"


# ---------------- 单元层 ----------------

def test_merge_all_lines_clears_previous_line():
    previous = AskIntent(metric="fpy", line="L3", start="2026-12-01", end="2026-12-07")
    current = AskIntent(metric="unknown", all_lines=True)

    merged = merge_intent(current, previous)

    assert merged.line is None  # 清除，而不是继承
    assert merged.metric == "fpy"  # 其余字段照常继承
    assert merged.start == previous.start


def test_merge_without_line_still_inherits():
    """没提产线 = 继承（原有行为不能被破坏）。"""
    previous = AskIntent(metric="fpy", line="L3")
    merged = merge_intent(AskIntent(metric="unknown"), previous)
    assert merged.line == "L3"


def test_validate_intent_normalizes_all_sentinels():
    """模型把"全部产线"写进 line 字段的各种写法都要归一化。"""
    for raw in ("ALL", "all", "*", "全部", "所有"):
        intent = validate_intent({"metric": "fpy", "line": raw})
        assert intent.line is None, raw
        assert intent.all_lines is True, raw


def test_rule_sql_has_no_line_filter_for_all_lines():
    intent = {"metric": "yield_with_rework", "all_lines": True,
              "start": "2026-12-01", "end": "2026-12-07"}
    sql = build_rule_sql(intent)
    assert ":line" not in sql
    assert "BETWEEN :start AND :end" in sql
