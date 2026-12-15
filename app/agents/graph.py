"""LangGraph 编排层（M5）：把管道从"手写生成器"重构为显式状态机。

为什么值得上状态机（面试点"Agent 和 workflow 的边界"）：
- 取数是确定性流程：意图 -> 口径闸门 -> (异常检测 | Text2SQL) -> 叙述
  每一步做什么、失败走哪，全部显式声明在图里 —— 可审查、可测试、可断点
- 自由 Agent（模型自主决定下一步）适合开放任务；这里越确定越可控

分层原则：
- graph.py 只做编排（节点/边/路由），完全不知道 SSE 的存在
- pipeline.py 只做传输（图节点输出 -> SSE 事件）
- 换传输协议（WebSocket / 批处理）时图不用动 —— 编排与传输解耦

节点输出的 state 键即"对外契约"：
  intent_info / caliber_info / sql_info / rows / answer / refusal / error
pipeline 按这些键映射事件。

checkpoint / 断点续跑 / human-in-the-loop：LangGraph 原生支持
（compile(checkpointer=...) + interrupt），本项目单请求内同步完成，
留作多步长任务（报表生成）场景的扩展位。
"""

from collections.abc import Callable
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.agents.intent import (
    AskIntent,
    extract_intent,
    merge_intent,
    resolve_dates,
)
from app.agents.knowledge_answer import answer_knowledge
from app.agents.narrator import compose_answer
from app.llm.backoff import RetriesExhausted
from app.llm.provider import LLMError, LLMProvider
from app.semantic.catalog import (
    CATALOG,
    KNOWLEDGE_ROUTE,
    ROUTE_LABELS,
    MetricDefinition,
    get_metric,
)
from app.semantic.knowledge_retrieval import get_knowledge_retriever
from app.services import anomaly_service, metrics_service
from app.text2sql.generator import SQLResult, Text2SQLFailed, generate_and_execute


class AgentState(TypedDict, total=False):
    question: str
    # parse_intent 产出
    merged: dict            # 序列化后的 AskIntent
    intent_info: dict       # intent 事件内容
    error: str              # 意图层失败（error 事件）
    # gate_caliber 产出
    metric: str
    definition_name: str
    caliber_info: dict      # caliber 事件内容
    refusal: str            # 口径拦截文案（answer 事件）
    store_session: bool     # 是否把本轮意图写入会话
    # anomaly_check 产出
    anomalies: list[dict]
    answer: str
    # text2sql 产出
    sql_info: dict | None   # sql 事件内容（降级路径为 None）
    rows: list[dict]
    # answer_knowledge 产出（知识问答路线）
    sources: list[dict]     # sources 事件内容：出处 id/title/category
    knowledge_info: dict    # knowledge 事件内容：检索概况
    # narrate 产出（answer）


def _clarify_hint() -> str:
    labels = "、".join(
        m.label for m in CATALOG if m.registered and m.enabled and not m.ambiguous
    )
    return (
        f"没能确定你要查的指标。口径库当前已登记：{labels}。"
        "可以试试：「L3 最近一周的良率」「各产线昨天的产量」「现在的 WIP 是多少」。"
    )


def _resolve_caliber(metric: str) -> tuple[MetricDefinition | None, str | None]:
    """口径状态机：歧义反问 / 未登记拒答 / 未上线降级 / 正常放行。"""
    definition = get_metric(metric)
    if definition is None:
        return None, _clarify_hint()
    if definition.ambiguous:
        return definition, definition.clarify_hint
    if not definition.registered:
        return definition, (
            f"「{definition.label}」的口径尚未在指标口径库登记，暂时无法查询。"
            "请联系数据治理登记口径（公式 + 数据来源 + 维度）后开放。"
        )
    if not definition.enabled:
        return definition, f"{definition.label}的查询能力将在后续里程碑上线。"
    return definition, None


def build_agent_graph(
    db: Session,
    provider: LLMProvider,
    *,
    previous: AskIntent | None = None,
    today: date | None = None,
    history: list[dict] | None = None,
):
    """构建并编译本次请求的 Agent 图。

    每请求编译一次小图（节点为闭包），代价 <1ms；如需复用可把
    db/provider 从 state 传入并全局编译 —— LangGraph 两种用法都支持。
    """
    today = today or date.today()
    # 检索单例：三处接线共用一份索引（建索引是进程级开销）。
    # 检索若抛错，各节点各自降级 —— 不让语义层故障拖垮主链路。
    retriever = get_knowledge_retriever()

    # ---------------- 节点定义 ----------------

    def parse_intent(state: AgentState) -> dict:
        question = state["question"]
        # 接线①：意图识别前召回候选指标。knowledge 路由标签常驻候选 ——
        # 它是"一类问题"的出口，检索按 kind=metric 取不到，但模型必须能选到。
        candidates: list[str] | None = None
        try:
            recalled = retriever.metric_candidates(question, k=4)
            if recalled:  # 空召回 = 退回全量词表，不把模型锁进空集合
                candidates = recalled + [KNOWLEDGE_ROUTE]
        except Exception:
            candidates = None  # 检索故障 -> 全量词表，行为同接线前
        try:
            intent = extract_intent(
                provider, question, previous, today=today, candidates=candidates
            )
            merged = merge_intent(intent, previous)
            merged = resolve_dates(merged, today)
        except (LLMError, RetriesExhausted) as exc:
            return {"error": f"意图抽取失败：{exc}"}
        info = {
            "metric": merged.metric,
            "start": merged.start.isoformat() if merged.start else None,
            "end": merged.end.isoformat() if merged.end else None,
            "line": merged.line,
            "all_lines": merged.all_lines,
            "group_by": merged.group_by,
            "confidence": merged.confidence,
        }
        if candidates is not None:
            info["candidates"] = candidates  # 候选写进事件，可审计模型看到了什么
        return {"merged": merged.model_dump(), "intent_info": info}

    def gate_caliber(state: AgentState) -> dict:
        merged = AskIntent.model_validate(state["merged"])
        # 知识问答是"一类问题"的路由出口，不是待查指标：不发口径事件、
        # 不写查询上下文，直接进入知识检索节点。
        if merged.metric == KNOWLEDGE_ROUTE:
            return {"metric": KNOWLEDGE_ROUTE, "store_session": False}
        definition, refusal = _resolve_caliber(merged.metric)
        if refusal is not None:
            return {"refusal": refusal}
        return {
            "metric": merged.metric,
            "definition_name": definition.name,
            "caliber_info": {
                "metric": definition.name,
                "label": definition.label,
                "formula": definition.formula,
                "caliber_note": definition.caliber_note,
                "tables": list(definition.tables),
                "dimensions": list(definition.dimensions),
            },
            "store_session": True,
        }

    def answer_from_knowledge(state: AgentState) -> dict:
        """接线③：知识问答路线 —— 检索证据 -> 带出处回答，不生成 SQL。"""
        question = state["question"]
        try:
            evidence = retriever.evidence_for_question(question, k=4)
        except Exception:
            evidence = []  # 检索故障 -> 明说没有，不编
        result = answer_knowledge(provider, question, evidence)
        sources = [
            {
                "id": h.id,
                "title": h.title,
                "category": h.category,
            }
            for h in result["evidence"]
            if h.id in result["sources"]
        ]
        return {
            "answer": result["answer"],
            "sources": sources,
            "knowledge_info": {
                "evidence_count": len(evidence),
                "cited": result["sources"],
                "degraded": result["degraded"],
            },
        }

    def anomaly_check(state: AgentState) -> dict:
        merged = AskIntent.model_validate(state["merged"])
        anomalies = anomaly_service.detect_scrap_anomalies(
            db, merged.start, merged.end, merged.line
        )
        scope = (
            f"{merged.line} 产线" if merged.line else "全部产线"
        ) + (
            f"，{merged.start} ~ {merged.end}"
            if merged.start
            else "，全时间范围"
        )
        answer = anomaly_service.narrate_anomalies(anomalies, scope)
        return {"anomalies": anomalies, "answer": answer}

    def run_text2sql(state: AgentState) -> dict:
        question = state["question"]
        merged = AskIntent.model_validate(state["merged"])
        definition = get_metric(state.get("definition_name") or merged.metric)

        try:
            result: SQLResult = generate_and_execute(
                db, provider, question, merged, definition, retriever=retriever
            )
        except Text2SQLFailed:
            rows = _registry_rows(merged)
            if rows is None:
                return {"error": "该指标暂无降级查询路径，请稍后重试或换标准问法。"}
            if not rows:
                return {"refusal": "没有查到数据。请确认时间范围或产线是否存在。"}
            return {"metric": merged.metric, "rows": rows, "sql_info": None}

        if not result.rows:
            return {"refusal": "没有查到数据。请确认时间范围或产线是否存在。"}
        return {
            "metric": merged.metric,
            "rows": result.rows,
            "sql_info": {
                "sql": result.sql,
                "params": result.params,
                "attempts": result.attempts,
            },
        }

    def narrate(state: AgentState) -> dict:
        merged = AskIntent.model_validate(state["merged"])
        answer = compose_answer(
            provider, state["question"], merged, state["rows"], history=history
        )
        return {"answer": answer}

    def _registry_rows(intent: AskIntent) -> list[dict] | None:
        metric = intent.metric
        if metric == "production":
            rows = metrics_service.production_daily(db, intent.start, intent.end, intent.line)
        elif metric in ("fpy", "yield_with_rework"):
            rows = metrics_service.yield_daily(db, intent.start, intent.end, intent.line)
        elif metric == "wip":
            rows = metrics_service.wip_rows(db, intent.start, intent.end, intent.line)
        else:
            return None
        return [r.model_dump(mode="json") for r in rows]

    # ---------------- 路由 ----------------

    def route_after_intent(state: AgentState) -> str:
        return "end" if state.get("error") else "gate"

    def route_after_gate(state: AgentState) -> str:
        if state.get("refusal"):
            return "end"
        if state.get("metric") == "anomaly":
            return "anomaly"
        if state.get("metric") == KNOWLEDGE_ROUTE:
            return "knowledge"
        return "query"

    def route_after_sql(state: AgentState) -> str:
        """拒答/错误直接终止；有数据才叙述。"""
        if state.get("refusal") or state.get("error"):
            return "end"
        return "narrate"

    # ---------------- 组装 ----------------

    builder: StateGraph = StateGraph(AgentState)
    builder.add_node("parse_intent", parse_intent)
    builder.add_node("gate_caliber", gate_caliber)
    builder.add_node("anomaly_check", anomaly_check)
    builder.add_node("knowledge", answer_from_knowledge)
    builder.add_node("text2sql", run_text2sql)
    builder.add_node("narrate", narrate)

    builder.add_edge(START, "parse_intent")
    builder.add_conditional_edges(
        "parse_intent",
        route_after_intent,
        {"end": END, "gate": "gate_caliber"},
    )
    builder.add_conditional_edges(
        "gate_caliber",
        route_after_gate,
        {
            "end": END,
            "anomaly": "anomaly_check",
            "knowledge": "knowledge",
            "query": "text2sql",
        },
    )
    builder.add_edge("knowledge", END)
    builder.add_conditional_edges(
        "text2sql",
        route_after_sql,
        {"end": END, "narrate": "narrate"},
    )
    builder.add_edge("anomaly_check", END)
    builder.add_edge("narrate", END)

    return builder.compile()
