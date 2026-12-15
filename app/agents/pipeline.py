"""Agent 管道（M5 版）：LangGraph 编排 + SSE 传输层。

M5 相比 M4 的结构变化：
- 编排逻辑移入 app/agents/graph.py（显式状态机，不知道 SSE 存在）
- 本文件只剩"传输映射"：图的节点增量(stream_mode="updates") -> SSE 帧
- 新增 anomaly 路由（确定性检测器，不走 Text2SQL）
- 会话升级：last_intent + history（短期记忆，超窗 LLM 摘要压缩）

事件序列（由图拓扑决定）：
  正常查询:  session -> intent -> caliber -> [sql] -> data -> answer -> done
  异常检测:  session -> intent -> caliber -> data -> answer -> done
  知识问答:  session -> intent -> knowledge -> sources -> answer -> done
  口径拦截:  session -> intent -> answer -> done
  意图失败:  session -> error -> done
"""

import json
import os
import uuid
from collections.abc import Generator
from datetime import date

from sqlalchemy.orm import Session

from app.agents.graph import build_agent_graph
from app.agents.history import append_history, recent_for_narration
from app.agents.intent import AskIntent
from app.llm.provider import LLMProvider
from app.observability.tracer import Trace, TracedProvider
from app.semantic.catalog import get_metric
from app.services import chat_service
from app.session import SessionStore

MAX_ROWS_IN_EVENT = 200


def sse_event(event: str, data: dict) -> str:
    """SSE 帧：event: <名称>\\ndata: <json>\\n\\n"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def stream_answer(
    db: Session,
    provider: LLMProvider,
    sessions: SessionStore,
    question: str,
    session_id: str | None,
    today: date | None = None,
) -> Generator[str, None, None]:
    """/ask 的传输层：跑图、按节点增量映射 SSE、维护会话、产出 trace、消息落库。"""
    sid = session_id or uuid.uuid4().hex[:12]
    yield sse_event("session", {"session_id": sid})

    # 会话状态：上一轮意图（供 merge）+ 对话历史（供叙述上下文）
    # 两级：内存热缓存（SessionStore）-> 库冷恢复（chat_messages，服务重启后不丢）
    prev_state = sessions.get(sid)
    if prev_state is not None:
        previous = (
            AskIntent.model_validate(prev_state["last_intent"])
            if prev_state.get("last_intent")
            else None
        )
        history = prev_state.get("history", []) or []
    else:
        previous, history = chat_service.load_session_state(db, sid)

    # 用户消息先落库（客户端断流也不丢提问记录）
    chat_service.record_message(db, sid, "user", question)

    # 观测：包装 provider，业务/图不用知道 trace 的存在
    trace = Trace(trace_id=sid)
    traced = TracedProvider(provider, trace)

    graph = build_agent_graph(
        db,
        traced,
        previous=previous,
        today=today,
        history=recent_for_narration(history),
    )

    # 副作用前移原则：会话写入紧跟对应事件，而不是攒到流末尾 ——
    # SSE 客户端随时可能断开（用户关页面/代理截断），生成器会被取消，
    # 放在末尾的写操作会静默丢失。这是流式接口和普通接口的关键差异。
    final: dict = {}
    for update in graph.stream({"question": question}, stream_mode="updates"):
        node, delta = next(iter(update.items()))
        final.update(delta)
        yield from _emit_node(node, delta)

        if delta.get("store_session") and final.get("merged"):
            # 口径闸门一通过就固化本轮意图（供下一轮 merge）
            sessions.put(sid, last_intent=final["merged"])
        if delta.get("answer"):
            # 回答一出现就入历史（含摘要压缩），不等流结束
            sessions.put(
                sid, history=append_history(provider, history, question, delta["answer"])
            )
            # assistant 消息落库（带本轮合并意图，供重启后冷恢复 merge）
            chat_service.record_message(
                db, sid, "assistant", delta["answer"],
                merged=final.get("merged"),
            )

    # trace 事件：LLM 调用数/耗时/token 估算/span 明细（观测闭环）
    summary = trace.summary()
    yield sse_event("trace", summary)
    trace_dir = os.getenv("TRACE_DIR")
    if trace_dir:
        trace.export_jsonl(trace_dir)  # 生产换 Langfuse/OTel exporter

    yield sse_event("done", {})


def _emit_node(node: str, delta: dict) -> Generator[str, None, None]:
    """节点增量 -> SSE 事件。图的每个 state 键在这里变成对外契约。"""
    if node == "parse_intent":
        if delta.get("error"):
            yield sse_event("error", {"message": delta["error"]})
        elif delta.get("intent_info"):
            info = dict(delta["intent_info"])
            definition = get_metric(info.get("metric", ""))
            info["metric_label"] = definition.label if definition else info.get("metric")
            yield sse_event("intent", info)

    elif node == "gate_caliber":
        if delta.get("refusal"):
            yield sse_event("answer", {"text": delta["refusal"]})
        elif delta.get("caliber_info"):
            yield sse_event("caliber", delta["caliber_info"])

    elif node == "anomaly_check":
        anomalies = delta.get("anomalies", [])
        if anomalies:
            yield sse_event(
                "data",
                {
                    "metric": "anomaly",
                    "total_rows": len(anomalies),
                    "rows": anomalies[:MAX_ROWS_IN_EVENT],
                },
            )
        yield sse_event("answer", {"text": delta["answer"]})

    elif node == "text2sql":
        if delta.get("error"):
            yield sse_event("error", {"message": delta["error"]})
        elif delta.get("refusal"):
            yield sse_event("answer", {"text": delta["refusal"]})
        else:
            if delta.get("sql_info"):
                yield sse_event("sql", delta["sql_info"])
            rows = delta.get("rows", [])
            yield sse_event(
                "data",
                {
                    "metric": delta.get("metric", ""),
                    "total_rows": len(rows),
                    "rows": rows[:MAX_ROWS_IN_EVENT],
                },
            )

    elif node == "knowledge":
        # 出处先于回答发出：前端能在答案出现时就渲染引用，而不是等流结束再补
        if delta.get("sources") or delta.get("knowledge_info"):
            yield sse_event(
                "sources",
                {
                    "sources": delta.get("sources", []),
                    "info": delta.get("knowledge_info", {}),
                },
            )
        if delta.get("answer"):
            yield sse_event("answer", {"text": delta["answer"]})

    elif node == "narrate":
        if delta.get("answer"):
            yield sse_event("answer", {"text": delta["answer"]})
