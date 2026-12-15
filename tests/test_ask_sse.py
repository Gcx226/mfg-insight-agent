"""/ask SSE 端到端测试：事件序列 / 澄清 / 多轮合并 / 空结果拒答 / 降级路径。"""

import json

from app.llm.provider import LLMError, MockProvider, get_llm


def parse_sse(text: str) -> list[tuple[str, dict]]:
    """把 SSE 文本流解析成 (event, data) 列表。"""
    events = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        event = ""
        data = {}
        for line in block.split("\n"):
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        events.append((event, data))
    return events


def _ask(client, question: str, session_id: str | None = None) -> list[tuple[str, dict]]:
    body = {"question": question}
    if session_id:
        body["session_id"] = session_id
    resp = client.post("/api/v1/ask", json=body)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    return parse_sse(resp.text)


def names_of(events):
    return [e for e, _ in events]


def test_ask_full_flow_yields_sql_event(client):
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    events = _ask(client, "L3 最近一周的良率")
    names = names_of(events)

    # M4 起事件序列：session -> intent -> caliber -> sql -> data -> answer -> done
    assert names == ["session", "intent", "caliber", "sql", "data", "answer", "trace", "done"]

    caliber = dict(events)["caliber"]
    assert caliber["metric"] == "yield_with_rework"
    assert "requalified" in caliber["formula"]
    assert "rework_results" in caliber["tables"]
    assert "wip_snapshots" not in caliber["tables"]  # 只给相关表

    sql = dict(events)["sql"]
    assert "SELECT" in sql["sql"].upper()
    assert "LIMIT 200" in sql["sql"].upper()
    assert sql["attempts"] == 0  # 一次成功
    assert sql["params"]["line"] == "L3"  # 参数来自意图，不是模型

    data = dict(events)["data"]
    assert data["total_rows"] > 0
    row = data["rows"][0]
    assert {"date", "input_qty", "qualified_qty", "fpy", "yield_with_rework"} <= set(row)

    answer = dict(events)["answer"]["text"]
    assert answer.strip() != ""


def test_sql_prompt_contains_only_relevant_tables(client, llm_mock):
    """M4 schema 路由：问良率时 SQL prompt 不应包含 WIP/工单表。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    _ask(client, "L3 最近一周的良率")

    sql_calls = [
        messages
        for messages in llm_mock.calls
        if any(
            m["role"] == "system" and "SQL 生成器" in m["content"]
            for m in messages
        )
    ]
    assert sql_calls, "应该有 SQL 生成的 LLM 调用"
    system = sql_calls[0][0]["content"]
    assert "rework_results" in system  # 良率相关
    assert "production_records" in system
    assert "wip_snapshots" not in system  # 无关表被路由掉了
    assert "work_orders" not in system
    assert "口径公式" in system  # 口径来自知识库


def test_ask_ambiguous_caliber_clarifies(client):
    """口径歧义：没说清按哪种算 -> 反问，不硬查。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    events = _ask(client, "上周的合格率怎么样")
    names = names_of(events)
    assert names == ["session", "intent", "answer", "trace", "done"]
    assert "data" not in names and "sql" not in names  # 拒绝执行
    answer = dict(events)["answer"]["text"]
    assert "直通率" in answer and "含返工" in answer


def test_ask_unregistered_caliber_refuses(client):
    """口径未登记 -> 拒答并引导找数据治理。"""
    events = _ask(client, "交付达成率怎么样")
    names = names_of(events)
    assert "data" not in names
    answer = dict(events)["answer"]["text"]
    assert "未" in answer and "登记" in answer


def test_ask_sql_numbers_match_service_endpoint(client):
    """端到端对标：SQL 路径与手写 HTTP 接口算出同一个数。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    events = _ask(client, "L3 最近一周的良率")
    rows = dict(events)["data"]["rows"]

    baseline = client.get("/api/v1/metrics/quality/yield", params={"line": "L3"}).json()
    base_by_date = {b["date"]: b for b in baseline}

    for r in rows:
        b = base_by_date[r["date"]]
        assert r["input_qty"] == b["input_qty"]
        assert r["qualified_qty"] == b["qualified_qty"]
        assert abs(r["fpy"] - b["fpy"]) < 1e-6
        assert abs(r["yield_with_rework"] - b["yield_with_rework"]) < 1e-6


def test_ask_unknown_metric_clarifies(client):
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    events = _ask(client, "今天天气怎么样")
    names = names_of(events)
    assert "data" not in names  # 不查询
    answer = dict(events)["answer"]["text"]
    assert "良率" in answer or "产量" in answer  # 给出可用的问法示例


def test_ask_anomaly_detects_injected_l3_degradation(client):
    """M5 核心验收：埋了 14 天的 L3 真异常被完整查出，无误报。"""
    client.post("/api/v1/admin/reseed", json={"days": 30, "seed": 42})
    events = _ask(client, "L3 最近有什么异常")
    names = names_of(events)

    # 异常路径：session -> intent -> caliber -> data -> answer -> done（无 sql）
    assert names == ["session", "intent", "caliber", "data", "answer", "trace", "done"]

    data = dict(events)["data"]
    assert data["metric"] == "anomaly"
    assert data["total_rows"] == 14
    assert all(r["line"] == "L3" for r in data["rows"])

    answer = dict(events)["answer"]["text"]
    assert "L3" in answer
    assert "建议" in answer  # 报告带行动建议
    # 检测口径（稳健基线）写在 caliber 事件里，可追溯
    caliber = dict(events)["caliber"]
    assert "3σ" in caliber["formula"]


def test_ask_empty_result_refuses_instead_of_hallucinating(client):
    """空结果必须明说，不能编 —— 拒答原则。"""
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    events = _ask(client, "2020年初的WIP")
    names = names_of(events)
    assert "data" not in names
    assert "没有查到" in dict(events)["answer"]["text"]


def test_ask_session_merge_multi_turn(client):
    """第二轮「按产线分呢」继承第一轮的 L3 和时间窗口。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})

    first = _ask(client, "L3 最近一周的良率")
    sid = dict(first)["session"]["session_id"]

    second = _ask(client, "按产线分呢", session_id=sid)
    intent = dict(second)["intent"]
    assert intent["line"] == "L3"  # 继承
    assert intent["group_by"] == "line"  # 本轮新增
    assert "sql" in names_of(second)
    assert "data" in names_of(second)


class AlwaysBadSQLProvider(MockProvider):
    """SQL 永远非法 —— 触发管道降级到注册表。"""

    def chat_json(self, messages, *, model=None):
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        if "SQL 生成器" in system:
            return {"sql": "DROP TABLE production_records"}
        return super().chat_json(messages, model=model)


def test_ask_falls_back_to_registry_when_sql_always_fails(client):
    """Text2SQL 彻底失败 -> 无 sql 事件 -> 数据仍来自确定性注册表。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    app = client.app
    app.dependency_overrides[get_llm] = lambda: AlwaysBadSQLProvider()
    try:
        events = _ask(client, "L3 最近一周的良率")
    finally:
        app.dependency_overrides.pop(get_llm, None)

    names = names_of(events)
    assert "sql" not in names  # SQL 路径失败，不亮出 SQL
    assert "data" in names  # 但数据仍在（降级成功）
    assert dict(events)["data"]["total_rows"] > 0
    assert "answer" in names


class NarrationFailProvider(MockProvider):
    """叙述调用永远失败 —— 触发模板兜底。"""

    def chat(self, messages, *, model=None):
        raise LLMError("narration down")


def test_ask_narration_falls_back_to_template(client):
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    app = client.app
    app.dependency_overrides[get_llm] = lambda: NarrationFailProvider()
    try:
        events = _ask(client, "L3 最近一周的良率")
    finally:
        app.dependency_overrides.pop(get_llm, None)

    answer = dict(events)["answer"]["text"]
    assert "暂不可用" in answer  # 模板兜底的标记
    assert "首行" in answer


def test_ask_new_session_each_time_without_id(client):
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    a = _ask(client, "L3 最近一周的良率")
    b = _ask(client, "L3 最近一周的良率")
    sid_a = dict(a)["session"]["session_id"]
    sid_b = dict(b)["session"]["session_id"]
    assert sid_a != sid_b


def test_ask_rejects_blank_question(client):
    resp = client.post("/api/v1/ask", json={"question": ""})
    assert resp.status_code == 422
