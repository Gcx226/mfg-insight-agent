"""对话持久化：消息落库 / 会话列表 / 重启冷恢复（merge 不断）。"""

from app.session import SessionStore, get_session_store
from tests.test_ask_sse import _ask, names_of


def test_messages_persisted_and_listed(client):
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})

    first = _ask(client, "L3 最近一周的良率")
    sid = dict(first)["session"]["session_id"]
    _ask(client, "按产线分呢", session_id=sid)
    _ask(client, "L3 最近有什么异常")  # 另一个会话

    # 会话列表：两个会话，最近活跃在前
    resp = client.get("/api/v1/sessions")
    assert resp.status_code == 200
    sessions = resp.json()["sessions"]
    assert len(sessions) == 2
    assert sessions[0]["session_id"] != sid  # 异常那个更晚
    titles = {s["session_id"]: s["title"] for s in sessions}
    assert titles[sid] == "L3 最近一周的良率"

    # 消息明细：user/assistant 交替，共 4 条
    resp = client.get(f"/api/v1/sessions/{sid}/messages")
    assert resp.status_code == 200
    messages = resp.json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[0]["content"] == "L3 最近一周的良率"
    assert messages[1]["metric"] == "yield_with_rework"  # 意图随回答落库


def test_session_restore_after_restart(client):
    """模拟服务重启：内存 SessionStore 全丢，靠 DB 冷恢复继续追问。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})

    first = _ask(client, "L3 最近一周的良率")
    sid = dict(first)["session"]["session_id"]

    # "重启"：换一个全新的空 SessionStore（内存清零，DB 还在）
    app = client.app
    app.dependency_overrides[get_session_store] = lambda: SessionStore()
    try:
        second = _ask(client, "按产线分呢", session_id=sid)
    finally:
        app.dependency_overrides.pop(get_session_store, None)

    # 冷恢复生效：追问依然继承 L3 + 时间窗口
    intent = dict(second)["intent"]
    assert intent["line"] == "L3"
    assert intent["group_by"] == "line"
    assert "sql" in names_of(second)


def test_unknown_session_returns_404(client):
    resp = client.get("/api/v1/sessions/no-such-sid/messages")
    assert resp.status_code == 404
