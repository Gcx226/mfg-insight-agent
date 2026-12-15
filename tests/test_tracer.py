"""Trace 层测试：span 记录 / Provider 包装 / SSE trace 事件。"""

import json

from app.llm.provider import LLMError, MockProvider
from app.observability.tracer import Trace, TracedProvider


def test_traced_provider_records_llm_spans():
    mock = MockProvider()
    trace = Trace(trace_id="t1")
    traced = TracedProvider(mock, trace)

    traced.chat_json([{"role": "system", "content": "SQL 生成器"}, {"role": "user", "content": "x"}])
    traced.chat([{"role": "system", "content": "分析结论"}, {"role": "user", "content": "y"}])

    summary = trace.summary()
    assert summary["llm_calls"] == 2
    assert summary["llm_ms"] >= 0
    assert summary["prompt_chars"] > 0
    kinds = {s["name"] for s in summary["spans"]}
    assert kinds == {"llm.chat_json", "llm.chat"}


def test_traced_provider_records_errors():
    class Failing(MockProvider):
        def chat_json(self, messages, *, model=None):
            raise LLMError("boom")

    trace = Trace()
    traced = TracedProvider(Failing(), trace)
    try:
        traced.chat_json([{"role": "user", "content": "x"}])
    except LLMError:
        pass
    summary = trace.summary()
    assert summary["errors"] == ["boom"]


def test_sse_emits_trace_event(client):
    """端到端：/ask 事件流末尾带 trace 摘要（LLM 调用数/耗时/估算 token）。"""
    client.post("/api/v1/admin/reseed", json={"days": 10, "seed": 42})
    resp = client.post("/api/v1/ask", json={"question": "L3 最近一周的良率"})
    events = []
    for block in resp.text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        for line in block.split("\n"):
            if line.startswith("event: "):
                events.append(line[7:].strip())
            elif line.startswith("data: ") and line[6:].startswith('{"trace_id"'):
                payload = json.loads(line[6:])

    assert "trace" in events
    assert events[-1] == "done"
    assert payload["llm_calls"] >= 2  # 意图 + SQL + 叙述
    assert "est_tokens" in payload and "total_ms" in payload
