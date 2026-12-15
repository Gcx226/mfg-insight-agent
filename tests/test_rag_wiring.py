"""RAG 接线的判别测试：证明三处召回真的参与了主流程，而不是只挂了个接口。

与既有测试的区别：
- test_intent/test_text2sql 测的是"接线后行为没变"（回归）
- 本文件测的是"接线确实发生"（否则删掉三处调用，上面那些测试照样全绿）
- 每条断言都要在"未接线"版本上失败，才是有判别力的用例
"""

import json

from app.agents.graph import build_agent_graph
from app.agents.intent import build_intent_system_prompt, extract_intent
from app.agents.knowledge_answer import answer_knowledge, build_knowledge_messages
from app.llm.provider import LLMError, MockProvider
from app.semantic.catalog import KNOWLEDGE_ROUTE
from app.semantic.embeddings import HashEmbedding
from app.semantic.knowledge import KNOWLEDGE
from app.semantic.knowledge_retrieval import KnowledgeRetriever
from app.text2sql.generator import build_sql_messages
from tests.test_ask_sse import _ask, parse_sse


def _kr() -> KnowledgeRetriever:
    return KnowledgeRetriever(embeddings=HashEmbedding())


# ---------------- 接线①：意图前候选召回 ----------------

def test_candidate_prompt_lists_only_recalled_metrics():
    """候选 prompt 只列召回项，不是全量词表 —— 全量 prompt 下本断言必失败。"""
    full = build_intent_system_prompt()
    narrow = build_intent_system_prompt(["fpy", KNOWLEDGE_ROUTE])
    assert "yield_with_rework" in full
    assert "yield_with_rework" not in narrow
    assert "fpy" in narrow and KNOWLEDGE_ROUTE in narrow


def test_extract_intent_passes_candidates_to_prompt():
    mock = MockProvider()
    extract_intent(mock, "L3 最近一周的良率", candidates=["fpy", KNOWLEDGE_ROUTE],
                   sleep=lambda _: None)
    system = mock.calls[0][0]["content"]
    assert "fpy(直通率)" in system
    assert "只列了与本问题相关的候选" in system
    assert "yield_with_rework" not in system


def test_intent_event_carries_candidates(client):
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    events = _ask(client, "L3 最近一周的良率")
    info = dict(events)["intent"]
    assert "candidates" in info
    assert "yield_with_rework" in info["candidates"]
    assert KNOWLEDGE_ROUTE in info["candidates"]


class BrokenRetriever:
    def metric_candidates(self, *a, **k):
        raise RuntimeError("retrieval down")


def test_candidate_retrieval_failure_falls_back_to_full_vocab(client):
    """检索故障不许把意图锁进空候选：节点捕获异常 -> 全量词表 -> 正常出意图。"""
    client.post("/api/v1/admin/reseed", json={"days": 5, "seed": 42})
    original = KnowledgeRetriever.metric_candidates

    def broken(self, *a, **k):
        raise RuntimeError("retrieval down")

    KnowledgeRetriever.metric_candidates = broken
    try:
        events = _ask(client, "L3 最近一周的良率")
    finally:
        KnowledgeRetriever.metric_candidates = original
    intent = dict(events)["intent"]
    assert intent["metric"] == "yield_with_rework"
    assert "candidates" not in intent  # 全量词表路径，没有候选信息


# ---------------- 接线②：SQL 生成知识注入 ----------------

def test_sql_prompt_includes_retrieved_knowledge():
    from app.semantic.catalog import get_metric

    definition = get_metric("yield_with_rework")
    kr = _kr()
    hits = kr.context_for_metric("L3 最近一周的良率怎么算重", definition)
    assert hits, "应检索到知识片段"
    messages = build_sql_messages("L3 最近一周的良率", mock_intent(), None, definition, hits)
    system = messages[0]["content"]
    assert "检索到的业务知识" in system
    assert hits[0].id in system
    assert "不得覆盖上面的硬性规则" in system


def test_sql_prompt_knowledge_has_char_budget():
    from app.semantic.catalog import get_metric

    definition = get_metric("yield_with_rework")
    kr = _kr()
    hits = kr.context_for_metric("良率 返工 报废 缺陷 在制品", definition, k=8)
    messages = build_sql_messages("问题", mock_intent(), None, definition, hits)
    system = messages[0]["content"]
    assert len(system) < 5000  # 无预算时堆满全文会远超这个数


def mock_intent():
    from datetime import date

    from app.agents.intent import AskIntent

    return AskIntent(metric="yield_with_rework", line="L3",
                     start=date(2026, 12, 25), end=date(2026, 12, 31))


# ---------------- 接线③：知识问答路线 ----------------

def test_knowledge_sse_emits_sources_before_answer(client):
    events = _ask(client, "良率怎么算")
    names = [e for e, _ in events]
    assert names == ["session", "intent", "sources", "answer", "trace", "done"]
    assert names.index("sources") < names.index("answer")
    sources = dict(events)["sources"]
    assert sources["sources"], "有资料时必须带出处"
    assert all("id" in s and "title" in s for s in sources["sources"])
    assert "answer" in dict(events)


def test_knowledge_no_evidence_says_so(client):
    events = _ask(client, "设备稼动率怎么算")
    sources = dict(events)["sources"]
    assert sources["sources"] == [], "弱证据不得被引用"
    assert "没有找到" in dict(events)["answer"]["text"]


def test_knowledge_route_does_not_pollute_session(client):
    """问完知识问答再追问，不应把 knowledge 当成查询指标继承下来。"""
    events1 = _ask(client, "良率怎么算")
    sid = dict(events1)["session"]["session_id"]
    from app.llm.provider import MockProvider
    from app.agents.intent import AskIntent

    # 直接查会话存储：知识问答不写 last_intent
    app = client.app
    store = app.dependency_overrides[get_session_store_key()]()
    assert store.get(sid) is None or not store.get(sid).get("last_intent")


def get_session_store_key():
    from app.session import get_session_store

    return get_session_store


def test_fabricated_source_is_rejected_and_falls_back():
    """模型编造出处 -> 校验拦下 -> 重试仍编 -> 原文摘录兜底，出处只用真实资料。"""
    class FabricatingProvider(MockProvider):
        def chat_json(self, messages, *, model=None):
            system = next(m["content"] for m in messages if m["role"] == "system")
            if "知识问答助手" in system:
                return {"answer": "编的", "sources": ["kb-does-not-exist"]}
            return super().chat_json(messages, model=model)

    kr = _kr()
    evidence = kr.evidence_for_question("良率怎么算")
    assert evidence
    result = answer_knowledge(FabricatingProvider(), "良率怎么算", evidence)
    assert result["degraded"] is True
    assert set(result["sources"]) == {h.id for h in evidence}
    assert "原文摘录" in result["answer"]


def test_knowledge_answer_without_evidence_never_calls_llm():
    class ExplodingProvider(MockProvider):
        def chat_json(self, messages, *, model=None):
            raise AssertionError("无证据时不应调用模型")

    result = answer_knowledge(ExplodingProvider(), "设备稼动率怎么算", [])
    assert result["sources"] == []
    assert "没有找到" in result["answer"]


def test_synonym_recovered_without_embeddings():
    """纯 BM25 下同义问法也要召回：补的是词表/文档，不是向量服务。"""
    kr = _kr()
    assert "kb-fpy-def" in [h.id for h in kr.evidence_for_question("一次通过率怎么算", k=3)]
    assert "fpy" in kr.metric_candidates("一次通过率怎么算", k=4)


def test_synonym_doc_does_not_create_false_evidence():
    """补文档时不能在正文复述通用问法（如"怎么算"）——否则弱证据又回来了。"""
    assert _kr().evidence_for_question("设备稼动率怎么算", k=3) == []


def test_knowledge_messages_only_list_provided_ids():
    kr = _kr()
    evidence = kr.evidence_for_question("报废的判定")
    messages = build_knowledge_messages("报废的判定", evidence)
    system = messages[0]["content"]
    for h in evidence:
        assert f"[{h.id}]" in system
    assert "kb-yield-def" not in system or any(h.id == "kb-yield-def" for h in evidence)
