"""生产异常检测（M5 的"工具"）。

为什么是确定性代码而不是让 LLM 判断：告警数字必须可复现、可审计 ——
"为什么告警"要能拿统计过程回答，不能拿"模型觉得"回答。

三种口径（任一命中即标记，方法名会写进结果）：
1. 稳健 3σ：按产线独立计算每日报废率的中位数与 MAD（1.4826*MAD ≈ 稳健σ），
   偏离 z > 3 判异常。用中位数/MAD 而不是均值/方差：异常点本身会污染均值
   （掩蔽效应，swamping/masking），稳健统计不受影响 —— 这是本检测器
   能在"异常已存在"的数据里算出干净基线的原因
2. 基线倍率：当日报废率 > 产线中位数 × 2.5
3. 环比：当日报废率 > 前一日 × 3（捕捉突变日）

防御：每线数据不足 5 天不下统计结论（样本太少）。
"""

import statistics
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Line, ProductionRecord

Z_THRESHOLD = 3.0
RATIO_THRESHOLD = 2.5
DAY_OVER_DAY_THRESHOLD = 3.0
MIN_SAMPLE_PER_LINE = 5


def _daily_scrap_rates(
    db: Session,
    start: date | None,
    end: date | None,
    line: str | None,
) -> dict[str, list[tuple[str, float]]]:
    """每产线每日报废率序列：{line_code: [(date, scrap_rate), ...]}（按日期升序）。"""
    stmt = (
        select(
            Line.code,
            ProductionRecord.record_date,
            func.sum(ProductionRecord.scrap_qty),
            func.sum(ProductionRecord.input_qty),
        )
        .join(Line, ProductionRecord.line_id == Line.id)
        .group_by(Line.code, ProductionRecord.record_date)
        .order_by(ProductionRecord.record_date)
    )
    if start:
        stmt = stmt.where(ProductionRecord.record_date >= start)
    if end:
        stmt = stmt.where(ProductionRecord.record_date <= end)
    if line:
        stmt = stmt.where(Line.code == line)

    series: dict[str, list[tuple[str, float]]] = {}
    for line_code, d, scrap, inp in db.execute(stmt):
        rate = (scrap or 0) / (inp or 1)
        series.setdefault(line_code, []).append((d.isoformat(), rate))
    return series


def detect_scrap_anomalies(
    db: Session,
    start: date | None = None,
    end: date | None = None,
    line: str | None = None,
) -> list[dict]:
    """检测异常日。返回按日期倒序的 [{line, date, rate, baseline, methods}]。"""
    anomalies: list[dict] = []
    for line_code, points in _daily_scrap_rates(db, start, end, line).items():
        if len(points) < MIN_SAMPLE_PER_LINE:
            continue  # 样本不足，不给统计结论
        rates = [r for _, r in points]
        median = statistics.median(rates)
        mad = statistics.median(abs(r - median) for r in rates)
        robust_sigma = 1.4826 * mad

        prev_rate: float | None = None
        for d, rate in points:
            methods: list[str] = []
            if robust_sigma > 0:
                z = (rate - median) / robust_sigma
                if z > Z_THRESHOLD:
                    methods.append(f"3σ(稳健z={z:.1f})")
            if median > 0 and rate > median * RATIO_THRESHOLD:
                methods.append(f"基线倍率({rate:.1%} > {median:.1%}×{RATIO_THRESHOLD})")
            if prev_rate is not None and prev_rate > 0 and rate > prev_rate * DAY_OVER_DAY_THRESHOLD:
                methods.append(f"环比(>前日{prev_rate:.1%}×{DAY_OVER_DAY_THRESHOLD})")
            if methods:
                anomalies.append(
                    {
                        "line": line_code,
                        "date": d,
                        "scrap_rate": round(rate, 4),
                        "baseline_rate": round(median, 4),
                        "methods": methods,
                    }
                )
            prev_rate = rate

    anomalies.sort(key=lambda a: (a["date"], a["line"]), reverse=True)
    return anomalies


def narrate_anomalies(anomalies: list[dict], scope: str) -> str:
    """异常报告（确定性模板，不走 LLM：告警数字必须逐字可复现）。"""
    if not anomalies:
        return (
            "没有检测到异常。检测口径：报废率 稳健3σ / 基线倍率(×2.5) / 环比(×3)，"
            "按产线独立计算基线。"
        )

    by_line: dict[str, list[dict]] = {}
    for a in anomalies:
        by_line.setdefault(a["line"], []).append(a)

    parts = [f"检测到 {len(anomalies)} 个异常日（{scope}）："]
    for line_code, items in sorted(by_line.items()):
        dates = sorted(i["date"] for i in items)
        baseline = items[0]["baseline_rate"]
        worst = max(items, key=lambda i: i["scrap_rate"])
        parts.append(
            f"- {line_code}：{dates[0]} ~ {dates[-1]} 共 {len(items)} 天，"
            f"报废率最高 {worst['scrap_rate']:.1%}（该线基线 {baseline:.1%}），"
            f"命中口径：{worst['methods'][0]}"
        )
    parts.append("建议：核查异常时段的物料批次与设备参数变更记录。")
    return "\n".join(parts)
