"""指标口径知识库（语义层的核心）。

这是把"数据治理"经验转成 Agent 架构的地方：口径是一等公民，带生命周期状态：

- ambiguous=True     口径有歧义（"合格率"没说清按哪种算）→ 管道反问，不硬查
- registered=False   指标存在但口径还没登记 → 拒答并提示找数据治理登记
- enabled=False      口径已登记但查询实现未上线（anomaly 在 M5）→ 优雅降级
- 其余               正常：formula + caliber_note + tables + sql_hint 供 Text2SQL

Text2SQL 的模型 prompt 从这里取口径 —— 模型不再"猜"公式，
口径对错的责任从模型转移到知识库（可治理、可评审、可版本化）。
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class MetricDefinition:
    name: str
    label: str
    aliases: tuple[str, ...] = ()
    formula: str = ""
    caliber_note: str = ""
    tables: tuple[str, ...] = ()
    dimensions: tuple[str, ...] = ()
    sql_hint: str = ""
    registered: bool = True
    enabled: bool = True
    ambiguous: bool = False
    clarify_hint: str = ""


CATALOG: tuple[MetricDefinition, ...] = (
    MetricDefinition(
        name="production",
        label="产量",
        aliases=("产出", "投入量", "生产量"),
        formula="SUM(input_qty)，按维度分组",
        caliber_note="产量口径 = 批次投入数（input_qty），不是合格数。",
        tables=("production_records", "lines", "products"),
        dimensions=("date", "line", "shift", "product"),
        sql_hint="按 record_date 分组；产线需 JOIN lines，产品需 JOIN products。",
    ),
    MetricDefinition(
        name="fpy",
        label="直通率",
        aliases=("一次合格率", "一次通过率", "first pass yield", "FPY"),
        formula="SUM(qualified_qty) / SUM(input_qty)",
        caliber_note="一次合格数 / 投入数，不含任何返工回流。返工后合格的批次不计入分子。",
        tables=("production_records", "lines"),
        dimensions=("date", "line", "shift", "product"),
        sql_hint="不需要关联 rework_results；口径只看 qualified_qty / input_qty。",
    ),
    MetricDefinition(
        name="yield_with_rework",
        label="良率(含返工)",
        aliases=("含返工良率", "最终良率", "良率"),
        formula="(SUM(qualified_qty) + SUM(requalified_qty)) / SUM(input_qty)",
        caliber_note="（一次合格 + 返工回流再合格）/ 投入数。返工回流按 lot_code 关联回批次，"
        "归属批次的生产日期（不是 return_date）。",
        tables=("production_records", "lines", "rework_results"),
        dimensions=("date", "line", "shift", "product"),
        sql_hint="rework_results 先按 lot_code 聚合 SUM(requalified_qty)，"
        "再 LEFT JOIN 回 production_records.lot_code，最后按 record_date 分组。",
    ),
    MetricDefinition(
        name="yield",
        label="合格率（口径未明）",
        aliases=("合格率", "质量合格情况", "合格情况"),
        formula="",
        caliber_note="用户未指明按哪种口径计算。",
        tables=(),
        ambiguous=True,
        clarify_hint=(
            "「合格率」在口径库里有两种算法：直通率（一次合格/投入，不含返工）"
            "和含返工良率（(一次合格+返工再合格)/投入）。请指明口径，"
            "例如「直通率」或「含返工的良率」。"
        ),
    ),
    MetricDefinition(
        name="scrap_rate",
        label="报废率",
        aliases=("报废比例", "scrap rate"),
        formula="SUM(scrap_qty) / SUM(input_qty)",
        caliber_note="报废数 / 投入数。返工数不计入报废。",
        tables=("production_records", "lines"),
        dimensions=("date", "line", "product"),
        sql_hint="口径只看 scrap_qty / input_qty，与返工表无关。",
    ),
    MetricDefinition(
        name="defect_density",
        label="缺陷密度",
        aliases=("缺陷率", "不良密度"),
        formula="SUM(defect qty) / SUM(input_qty)",
        caliber_note="缺陷数按 产线+日期 对齐投入数 —— defect_records 不绑批次，"
        "禁止按 lot_code 与批次合格数 join。",
        tables=("defect_records", "production_records", "lines"),
        dimensions=("date", "line", "defect_type"),
        sql_hint="defect_records 与 production_records 只能按 record_date + line_id 对齐。",
    ),
    MetricDefinition(
        name="wip",
        label="在制品",
        aliases=("在制品数量", "WIP", "在制"),
        formula="每日快照 wip_qty（存量，不做累计）",
        caliber_note="WIP 是时点存量。查「最新」用最新快照日期，禁止跨天 SUM。",
        tables=("wip_snapshots", "lines", "products"),
        dimensions=("date", "line", "product"),
        sql_hint="最新快照：snap_date = (SELECT MAX(snap_date) FROM wip_snapshots)。",
    ),
    MetricDefinition(
        name="delivery_rate",
        label="交付达成率",
        aliases=("交付率", "准时交付率"),
        formula="",
        caliber_note="业务侧已提出该指标，但口径尚未登记。",
        tables=(),
        registered=False,  # 口径未登记 -> 拒答并引导登记
    ),
    MetricDefinition(
        name="anomaly",
        label="生产异常",
        aliases=("异常", "异常预警", "异常检测", "有什么异常"),
        formula="报废率异常：稳健3σ（中位数/MAD，z>3）或 基线倍率（>中位数×2.5）或 环比（>前日×3）",
        caliber_note="按产线独立计算每日报废率的稳健基线（中位数/MAD，"
        "抗异常点污染）；每线样本不足 5 天不下统计结论。",
        tables=("production_records", "lines"),
        dimensions=("line", "date"),
        sql_hint="由确定性检测器执行（不走 Text2SQL），告警数字可复现可审计。",
    ),
    # 不是查询指标，而是一类问题：问定义、规则、处理方法等。
    # 命中后走知识问答路线（检索知识库 -> 带出处回答），见 graph.answer_knowledge。
    MetricDefinition(
        name="knowledge",
        label="知识问答",
        aliases=("怎么算", "是什么", "什么区别", "定义", "规范", "流程", "怎么办", "如何处理"),
        formula="",
        caliber_note="用户在问业务知识的定义、规则或处理方法，而不是要查询数据。",
        tables=(),
        dimensions=(),
        sql_hint="不生成 SQL；由知识库检索 + 带出处的回答完成。",
    ),
)

_BY_NAME: dict[str, MetricDefinition] = {m.name: m for m in CATALOG}

# 不是查询指标、而是一类问题的条目：它们出现在意图词表里供模型选择，
# 但不参与"指标检索"（否则「直通率怎么算」会被「怎么算」抢走第一名）。
ROUTE_LABELS: tuple[str, ...] = ("knowledge",)
KNOWLEDGE_ROUTE = "knowledge"


def get_metric(name: str) -> MetricDefinition | None:
    return _BY_NAME.get(name)


def catalog_all() -> list[MetricDefinition]:
    return list(CATALOG)


def catalog_names() -> list[str]:
    return [m.name for m in CATALOG]


def queryable_metrics() -> list[MetricDefinition]:
    """可查询的指标（不含路由标签）。"""
    return [m for m in CATALOG if m.name not in ROUTE_LABELS]


def mentions_metric(metric: MetricDefinition, query: str) -> bool:
    """问题里是否直接出现了指标的名称或别名（字面命中的确定性判定）。

    英文别名要求前后不是字母数字：「fpy」匹配"查一下 FPY"，但不匹配 "fpyxyz"。
    """
    lowered = query.lower()
    if metric.label.lower() in lowered:
        return True
    for alias in metric.aliases:
        alias = alias.lower()
        if alias.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", lowered):
                return True
        elif alias in lowered:
            return True
    return False


def metric_vocab_for_prompt(names: list[str] | None = None) -> str:
    """给意图抽取 prompt 的指标词表（带状态注释）—— 词表由知识库驱动，
    新增指标只改 catalog，不改 prompt 代码。

    names 为空给出全量词表；给出 names 时只列这些条目（意图识别前的候选召回）。
    """
    by_name = {m.name: m for m in CATALOG}
    selected = [by_name[n] for n in names if n in by_name] if names is not None else list(CATALOG)
    parts = []
    for m in selected:
        if m.name in ROUTE_LABELS:
            state = "（用户在问定义、规则、区别或处理方法，不是查数据）"
        elif m.ambiguous:
            state = "（用户没说清口径时输出）"
        elif not m.registered:
            state = "（口径未登记）"
        elif not m.enabled:
            state = "（后续版本上线）"
        else:
            state = ""
        parts.append(f"{m.name}({m.label}){state}")
    return " | ".join(parts) + " | unknown(不确定)"
