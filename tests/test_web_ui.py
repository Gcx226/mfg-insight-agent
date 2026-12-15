"""Web 前台 smoke test：静态页可访问，且不泄露服务端秘密。"""


def test_index_served_with_utf8(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "charset=utf-8" in response.headers["content-type"].lower()
    assert "生产数据智能问答" in response.text


def test_index_contains_streaming_client_and_safe_rendering(client):
    response = client.get("/")
    html = response.text
    assert "/api/v1/ask" in html
    assert "session_id" in html
    assert "api/v1/sessions" in html  # 历史会话列表/恢复
    assert "getReader()" in html  # 真正的增量流式消费，而不是等响应结束
    assert "textContent" in html  # 模型回答按纯文本渲染，避免 innerHTML 注入
    assert "api_key" not in html.lower()
    assert "LLM_API_KEY" not in html


def test_health_contract_used_by_ui(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
