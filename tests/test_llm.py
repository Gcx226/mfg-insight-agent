"""LLM 基础设施测试：退避重试 / JSON 解析 / 意图校验。"""

import pytest

from app.llm.backoff import RetriesExhausted, retry_with_backoff
from app.llm.provider import LLMError, MockProvider, _parse_json
from app.agents.intent import validate_intent


def test_backoff_succeeds_after_transient_failures():
    """前两次失败第三次成功：结果返回，且真的等了两次。"""
    delays: list[float] = []
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise LLMError("boom")
        return "ok"

    result = retry_with_backoff(flaky, retries=3, base_delay=0.5, sleep=delays.append)
    assert result == "ok"
    assert calls["n"] == 3
    assert len(delays) == 2
    # 指数退避：第二次等待应大于第一次
    assert delays[1] > delays[0]


def test_backoff_raises_when_exhausted():
    def always_fail() -> str:
        raise LLMError("down")

    with pytest.raises(RetriesExhausted):
        retry_with_backoff(always_fail, retries=2, base_delay=0.1, sleep=lambda s: None)


def test_parse_json_plain():
    assert _parse_json('{"metric": "wip"}') == {"metric": "wip"}


def test_parse_json_fenced():
    content = '```json\n{"metric": "wip", "line": "L3"}\n```'
    assert _parse_json(content)["line"] == "L3"


def test_parse_json_with_surrounding_text():
    content = '好的，解析结果是：{"metric": "wip"} 请查收。'
    assert _parse_json(content) == {"metric": "wip"}


def test_parse_json_no_json_raises():
    with pytest.raises(LLMError):
        _parse_json("模型抽风了，没有 JSON")


def test_validate_intent_rejects_unknown_metric():
    """校验即重试：词表外的 metric 是脏输出，必须打回。"""
    with pytest.raises(LLMError):
        validate_intent({"metric": "profit", "line": "L3"})


def test_validate_intent_accepts_known():
    intent = validate_intent({"metric": "wip", "line": "L3", "confidence": 0.9})
    assert intent.metric == "wip"
    assert intent.line == "L3"


def test_mock_provider_records_calls():
    mock = MockProvider()
    mock.chat_json([{"role": "user", "content": "L3 最近一周的良率"}])
    mock.chat_json([{"role": "user", "content": "随便"}])
    assert len(mock.calls) == 2
    assert mock.calls[0][0]["role"] == "user"
