"""轻量 trace 层：span 记录 + Provider 包装 + 落盘/exporter 扩展位。

定位（诚实分工）：这不是重新发明 Langfuse —— span 的数据结构
（name/kind/attributes/耗时）与 OpenTelemetry / Langfuse 对齐，
生产上把 `export()` 换成 OTel span exporter 或 Langfuse SDK 即可，
业务代码一行不用动（观测点和业务解耦）。

M6 记录的点：
- 每次 LLM 调用：模型、角色消息规模、字符量（token 估算 ~ chars/2，标注估算）、耗时、成败
- 整次问答：总耗时、LLM 调用次数
后续可加：SQL 执行 span、节点级 span（在 graph 节点里埋一行即可）。
"""

import json
import os
import time
import uuid
from dataclasses import dataclass, field

from app.llm.provider import LLMProvider


@dataclass
class Span:
    name: str
    kind: str  # "llm" | "agent" | ...
    start_ms: float
    end_ms: float | None = None
    attributes: dict = field(default_factory=dict)
    error: str | None = None

    @property
    def duration_ms(self) -> float:
        return (self.end_ms or self.start_ms) - self.start_ms

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "duration_ms": round(self.duration_ms, 1),
            "attributes": self.attributes,
            "error": self.error,
        }


class Trace:
    """一次问答的 span 集合。trace_id 对齐 SSE session 维度。"""

    def __init__(self, trace_id: str | None = None):
        self.trace_id = trace_id or uuid.uuid4().hex[:12]
        self.started_ms = time.monotonic() * 1000
        self.spans: list[Span] = []

    def start_span(self, name: str, kind: str, **attributes) -> Span:
        span = Span(name=name, kind=kind, start_ms=time.monotonic() * 1000,
                    attributes=attributes)
        return span

    def end_span(self, span: Span, error: str | None = None) -> Span:
        span.end_ms = time.monotonic() * 1000
        span.error = error
        self.spans.append(span)
        return span

    def summary(self) -> dict:
        llm_spans = [s for s in self.spans if s.kind == "llm"]
        return {
            "trace_id": self.trace_id,
            "total_ms": round(time.monotonic() * 1000 - self.started_ms, 1),
            "llm_calls": len(llm_spans),
            "llm_ms": round(sum(s.duration_ms for s in llm_spans), 1),
            "prompt_chars": sum(
                s.attributes.get("prompt_chars", 0) for s in llm_spans
            ),
            # 粗略估算（中文 ~2 字符/token）；真实 token 数以 API 返回为准
            "est_tokens": sum(s.attributes.get("prompt_chars", 0) for s in llm_spans) // 2,
            "errors": [s.error for s in self.spans if s.error],
            "spans": [s.to_dict() for s in self.spans],
        }

    def export_jsonl(self, directory: str) -> None:
        """落盘（TRACE_DIR 环境变量开启）。生产换 Langfuse/OTel exporter。"""
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{self.trace_id}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.summary(), f, ensure_ascii=False, indent=2)


class TracedProvider:
    """包装任意 LLMProvider：观测点与业务解耦（装饰器模式）。"""

    def __init__(self, inner: LLMProvider, trace: Trace):
        self._inner = inner
        self._trace = trace

    def _attrs(self, messages: list[dict], model: str | None) -> dict:
        return {
            "model": model or "default",
            "messages": len(messages),
            "prompt_chars": sum(len(m.get("content", "")) for m in messages),
        }

    def chat_json(self, messages: list[dict], *, model: str | None = None) -> dict:
        span = self._trace.start_span("llm.chat_json", "llm", **self._attrs(messages, model))
        try:
            result = self._inner.chat_json(messages, model=model)
        except Exception as exc:
            self._trace.end_span(span, error=str(exc)[:200])
            raise
        self._trace.end_span(span)
        return result

    def chat(self, messages: list[dict], *, model: str | None = None) -> str:
        span = self._trace.start_span("llm.chat", "llm", **self._attrs(messages, model))
        try:
            result = self._inner.chat(messages, model=model)
        except Exception as exc:
            self._trace.end_span(span, error=str(exc)[:200])
            raise
        self._trace.end_span(span)
        return result
