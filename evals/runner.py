"""评测 runner：跑 golden set、判定、出报告。

用法：
  pytest tests/test_eval.py          # 回归：30 条必须全绿（Mock）
  python -m evals.runner             # Mock：测管道，写 evals/report.md
  python -m evals.runner --real      # 真实模型：同一份用例测模型，写 evals/report_real_<模型>.md
"""

import time
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents.graph import build_agent_graph
from app.agents.intent import AskIntent
from app.llm.provider import LLMProvider, MockProvider
from app.seed import generate_data
from app.services import metrics_service
from evals.golden_set import EVAL_DAYS, EVAL_SEED, EVAL_TODAY, GOLDEN_CASES, Case


def _make_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    from app.models import Base

    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    db = Session()
    generate_data(db, days=EVAL_DAYS, seed=EVAL_SEED, end_date=EVAL_TODAY)
    db.commit()
    return db


def _run_graph(db, provider, question, previous=None):
    graph = build_agent_graph(db, provider, previous=previous, today=EVAL_TODAY)
    final: dict = {}
    for update in graph.stream({"question": question}, stream_mode="updates"):
        final.update(next(iter(update.values())))
    return final


def _check(case: Case, final: dict, db) -> list[str]:
    """返回失败清单（空 = 通过）。"""
    failures: list[str] = []
    exp = case.expect
    merged = final.get("merged") or {}

    if "metric" in exp and merged.get("metric") != exp["metric"]:
        failures.append(f"metric: 期望 {exp['metric']}，实际 {merged.get('metric')}")
    if "line" in exp and merged.get("line") != exp["line"]:
        failures.append(f"line: 期望 {exp['line']}，实际 {merged.get('line')}")
    for key in ("start", "end"):
        if key in exp:
            got = merged.get(key)
            got_iso = got.isoformat() if hasattr(got, "isoformat") else got
            if got_iso != exp[key]:
                failures.append(f"{key}: 期望 {exp[key]}，实际 {got_iso}")

    text = (final.get("refusal") or "") + (final.get("answer") or "")
    if "refusal_contains" in exp and exp["refusal_contains"] not in text:
        failures.append(f"拒答文案缺少关键词「{exp['refusal_contains']}」")
    if "refusal_contains" in exp and final.get("rows"):
        failures.append("拒答用例不应产生数据行")
    if "answer_contains" in exp and exp["answer_contains"] not in (final.get("answer") or ""):
        failures.append(f"回答缺少关键词「{exp['answer_contains']}」")

    if exp.get("anomaly_rows") is not None:
        got = len(final.get("anomalies") or [])
        if got != exp["anomaly_rows"]:
            failures.append(f"异常天数: 期望 {exp['anomaly_rows']}，实际 {got}")

    if exp.get("data_rows_gt") is not None:
        got = len(final.get("rows") or [])
        if not got > exp["data_rows_gt"]:
            failures.append(f"数据行数应 > {exp['data_rows_gt']}，实际 {got}")

    if "expect_sources" in exp:
        got_sources = final.get("sources") or []
        if exp["expect_sources"] and not got_sources:
            failures.append("知识问答应带出处，实际为空")
        if not exp["expect_sources"] and got_sources:
            failures.append(f"检索不到时应明说没有且无出处，实际引用了 {got_sources}")
        if exp.get("metric") == "knowledge" and final.get("sql_info"):
            failures.append("知识问答不应生成 SQL")

    if exp.get("match_service"):
        failures.extend(_match_service(merged, final.get("rows") or [], db))
    return failures


def _match_service(merged: dict, rows: list[dict], db) -> list[str]:
    """数值对标：Agent SQL 结果 vs 手写 service 查询（同一窗口/产线）。"""
    metric = merged.get("metric")
    start = merged.get("start")
    end = merged.get("end")
    line = merged.get("line")
    if metric not in ("production", "fpy", "yield_with_rework") or not rows:
        return ["对标用例缺少可比较的行"]

    if metric == "production":
        baseline = metrics_service.production_daily(db, start, end, line)
        b_input = sum(r.input_qty for r in baseline)
        b_qualified = sum(r.qualified_qty for r in baseline)
        cols = {"input_qty", "qualified_qty"}
    else:
        baseline = metrics_service.yield_daily(db, start, end, line)
        b_input = sum(r.input_qty for r in baseline)
        b_qualified = sum(r.qualified_qty for r in baseline)
        cols = {"input_qty", "qualified_qty"}

    if not cols <= set(rows[0].keys()):
        return [f"SQL 结果缺少对标列: {sorted(cols)}"]

    g_input = sum(r["input_qty"] for r in rows)
    g_qualified = sum(r["qualified_qty"] for r in rows)
    failures = []
    if g_input != b_input:
        failures.append(f"总投入不一致: SQL {g_input} vs service {b_input}")
    if g_qualified != b_qualified:
        failures.append(f"总合格不一致: SQL {g_qualified} vs service {b_qualified}")
    return failures


def run_all(provider: LLMProvider | None = None, *, provider_label: str = "Mock（理想模型）") -> dict:
    """跑全部用例。provider=None 用 Mock（离线确定性）。

    真实模型模式额外记录：自纠错轮次、是否降级到兜底查询、耗时 ——
    这三项是模型侧质量信号，Mock 下恒为 0/否。
    """
    provider = provider or MockProvider()
    db = _make_db()
    results = []

    for case in GOLDEN_CASES:
        previous = None
        if case.setup_question:
            setup_final = _run_graph(db, provider, case.setup_question)
            if setup_final.get("merged"):
                previous = AskIntent.model_validate(setup_final["merged"])
        started = time.perf_counter()
        final = _run_graph(db, provider, case.question, previous=previous)
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        failures = _check(case, final, db)
        sql_info = final.get("sql_info")
        results.append(
            {
                "id": case.id,
                "question": case.question,
                "dimensions": case.dimensions,
                "passed": not failures,
                "failures": failures,
                "elapsed_ms": elapsed_ms,
                "attempts": sql_info["attempts"] if sql_info else None,
                # 有数据行但没有 sql_info = Text2SQL 失败后降级到注册表查询
                "fell_back": bool(final.get("rows")) and sql_info is None,
                "got": {k: final.get("merged", {}).get(k) for k in ("metric", "line", "start", "end")} if final.get("merged") else {},
            }
        )

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    by_dim: dict[str, dict[str, int]] = {}
    for r in results:
        for dim in r["dimensions"]:
            d = by_dim.setdefault(dim, {"passed": 0, "total": 0})
            d["total"] += 1
            d["passed"] += 1 if r["passed"] else 0

    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "by_dimension": {k: v for k, v in sorted(by_dim.items())},
        "provider_label": provider_label,
        "fallback_count": sum(1 for r in results if r["fell_back"]),
        "avg_attempts": round(
            sum(r["attempts"] for r in results if r["attempts"] is not None)
            / max(1, sum(1 for r in results if r["attempts"] is not None)), 2
        ),
        "total_llm_wall_ms": sum(r["elapsed_ms"] for r in results),
        "results": results,
    }


def render_report(summary: dict) -> str:
    is_real = not summary.get("provider_label", "").startswith("Mock")
    lines = [
        "# Golden Set 评测报告",
        "",
        f"- 用例数：{summary['total']}",
        f"- 通过：{summary['passed']}（通过率 {summary['pass_rate']:.0%}）",
        "- 数据：seed=42，60 天，结束日 2026-12-31（完全可复现）",
        f"- Provider：{summary.get('provider_label', 'Mock（理想模型）')}",
        "",
    ]
    if is_real:
        lines += [
            "## 模型侧信号",
            "",
            f"- 降级到兜底查询的用例：{summary['fallback_count']}（Text2SQL 自纠错用尽后由确定性查询接管）",
            f"- 平均自纠错轮次：{summary['avg_attempts']}（0 = 一次生成即可执行）",
            f"- 用例累计墙钟耗时：{summary['total_llm_wall_ms'] / 1000:.0f} 秒（含前置问）",
            "",
        ]
    lines += [
        "## 分维度通过率",
        "",
        "| 维度 | 通过/总数 |",
        "|------|-----------|",
    ]
    labels = {
        "intent": "意图识别（指标正确）",
        "params": "参数解析（产线/时间窗口）",
        "accuracy": "数值正确（对标手写查询）",
        "refusal": "拒答正确（口径拦截/澄清）",
        "anomaly": "异常检测",
    }
    for dim, d in summary["by_dimension"].items():
        rate = f"{d['passed']}/{d['total']}"
        if d["passed"] != d["total"]:
            rate += f"（{d['passed'] / d['total']:.0%}）"
        lines.append(f"| {labels.get(dim, dim)} | {rate} |")

    cols = ["用例", "问题", "结果", "失败原因"]
    if is_real:
        cols += ["实际意图", "纠错轮次", "耗时(ms)"]
    lines += ["", "## 用例明细", "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in summary["results"]:
        status = "PASS" if r["passed"] else "FAIL"
        reason = "<br>".join(r["failures"]) if r["failures"] else ""
        row = [r["id"], r["question"], status, reason]
        if is_real:
            got = r.get("got", {})
            got_text = " / ".join(str(v) for v in got.values() if v is not None) or "—"
            attempts = "兜底" if r["fell_back"] else str(r["attempts"] if r["attempts"] is not None else "—")
            row += [got_text, attempts, str(r["elapsed_ms"])]
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |")
    return "\n".join(lines) + "\n"


def _real_provider():
    """按 .env / 环境变量构造真实 provider；没配 key 时明确报错而不是静默退回 Mock。"""
    from app import config
    from app.llm.provider import OpenAICompatProvider, get_llm

    if not config.LLM_API_KEY:
        raise SystemExit("未配置 LLM_API_KEY（见 .env.example），无法跑真实模型评测")
    provider = get_llm()
    if not isinstance(provider, OpenAICompatProvider):
        raise SystemExit("LLM_PROVIDER 被设为 mock，请改为 auto 后重试")
    return provider, f"{config.LLM_MODEL_INTENT} @ {config.LLM_BASE_URL}"


if __name__ == "__main__":
    import argparse
    import os

    parser = argparse.ArgumentParser(description="Golden set 评测")
    parser.add_argument("--real", action="store_true", help="用 .env 里的真实模型跑（默认 Mock）")
    parser.add_argument("--tag", default="", help="报告文件名后缀，用于区分不同版本（如 before / after）")
    args = parser.parse_args()

    if args.real:
        provider, label = _real_provider()
        summary = run_all(provider, provider_label=label)
        model_slug = label.split(" ")[0].replace("/", "_")
        suffix = f"_{args.tag}" if args.tag else ""
        report_path = os.path.join(
            os.path.dirname(__file__), f"report_real_{model_slug}{suffix}.md"
        )
    else:
        summary = run_all()
        report_path = os.path.join(os.path.dirname(__file__), "report.md")

    report = render_report(summary)
    print(report)
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report)
    print(f"report written: {report_path}")
    raise SystemExit(0 if summary["passed"] == summary["total"] else 1)
