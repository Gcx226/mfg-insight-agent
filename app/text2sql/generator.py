"""Text2SQL 生成器：prompt 构建（M4 起由口径知识库驱动）+ 自纠错循环。

M4 变化：SQL 的 system prompt 不再是静态全库 schema ——
- 口径（公式/说明/SQL 提示）来自 semantic/catalog 的 MetricDefinition
- 表结构只供给该指标的相关表（schema_route.schema_subset）
- 安全边界不变：guard 仍然校验全量表白名单（路由只是省 token，不放松安全）

循环形态（上限 T2S_MAX_FIX_ROUNDS=2）：

  生成 -> guard 校验 -> 参数构建 -> 执行
     ^                                    |
     +---- 失败原因回灌（校验错/参数错/执行错）<+

模型分级：SQL 生成用 LLM_MODEL_SQL（大模型），意图抽取用小模型。
"""

import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app import config
from app.agents.intent import AskIntent
from app.llm.backoff import retry_with_backoff
from app.llm.provider import LLMError, LLMProvider
from app.semantic.catalog import MetricDefinition, get_metric
from app.semantic.knowledge_retrieval import Hit
from app.semantic.schema_route import schema_subset
from app.text2sql.executor import PLACEHOLDER_RE, ParamError, build_params, execute_sql
from app.text2sql.guard import SQLGuardError, check_and_rewrite

# 知识注入的字符预算：提示词不是越长越好，无关片段会稀释硬规则的注意力。
KNOWLEDGE_CHAR_BUDGET = 1400

SQL_ROLE_MARKER = "SQL 生成器"  # Mock 按 system 标记路由调用类型

_FEW_SHOT = """示例：
问题：L2 最近 7 天的良率
意图：{"metric":"yield_with_rework","line":"L2","start":"2026-11-26","end":"2026-12-02"}
输出：{"sql": "SELECT p.record_date AS date, SUM(p.input_qty) AS input_qty, SUM(p.qualified_qty) AS qualified_qty, SUM(COALESCE(r.requalified_qty, 0)) AS requalified_qty, ROUND(CAST(SUM(p.qualified_qty) AS REAL) / SUM(p.input_qty), 4) AS fpy, ROUND(CAST(SUM(p.qualified_qty) + SUM(COALESCE(r.requalified_qty, 0)) AS REAL) / SUM(p.input_qty), 4) AS yield_with_rework FROM production_records p JOIN lines l ON p.line_id = l.id LEFT JOIN (SELECT lot_code, SUM(requalified_qty) AS requalified_qty FROM rework_results GROUP BY lot_code) r ON r.lot_code = p.lot_code WHERE l.code = :line AND p.record_date BETWEEN :start AND :end GROUP BY p.record_date ORDER BY p.record_date LIMIT 200"}"""

_HARD_RULES = """硬性规则：
1. 只能写一条 SELECT；只能使用"相关表"里列出的表
2. 值一律用占位符，禁止直接写值：
   - 日期范围: record_date BETWEEN :start AND :end
   - 产线: l.code = :line（需要 JOIN lines）
   - 产品: p.code = :product（需要 JOIN products）
   - 意图里 line 为空或 all_lines 为 true 表示全部产线：不要加任何产线过滤条件
3. 必须带 ORDER BY（时间序列按日期），结果加 LIMIT 200
4. 数值列别名用英文（input_qty / fpy / yield_with_rework 等）
5. 必须输出"必须包含的列"里列出的全部列，别名完全一致"""

# 输出列契约：每个指标必须返回的列（别名固定）。
# 作用：下游对标/前端渲染/叙述都依赖稳定的列名；模型少返回一列就算不达标。
REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "production": ("input_qty", "qualified_qty", "scrap_qty"),
    "fpy": ("input_qty", "qualified_qty", "fpy"),
    "yield_with_rework": ("input_qty", "qualified_qty", "fpy", "yield_with_rework"),
    "scrap_rate": ("input_qty", "scrap_qty", "scrap_rate"),
    "wip": ("wip_qty",),
    "defect_density": ("defect_qty", "defect_density"),
}


def _required_columns(metric: str) -> tuple[str, ...]:
    return REQUIRED_COLUMNS.get(metric, ())


def _knowledge_block(hits: list[Hit] | None, budget: int = KNOWLEDGE_CHAR_BUDGET) -> str:
    """检索知识 -> 注入提示词的文本块（带字符预算，超预算的片段整条丢弃）。

    每条带 id 是为了可追溯：发现模型被某条知识带偏时，能定位到具体文档。
    """
    if not hits:
        return ""
    lines = []
    used = 0
    for h in hits:
        piece = f"- [{h.id}] {h.title}：{h.text}"
        if used + len(piece) > budget:
            break
        lines.append(piece)
        used += len(piece)
    if not lines:
        return ""
    return (
        "检索到的业务知识（供理解口径用，不得覆盖上面的硬性规则）：\n"
        + "\n".join(lines)
    )


def build_sql_system_prompt(
    definition: MetricDefinition, knowledge: list[Hit] | None = None
) -> str:
    """按口径定义构建 system prompt：口径 + 相关表子集 + 知识 + 硬规则 + few-shot。

    knowledge 来自 KnowledgeRetriever.context_for_metric（数据字典 + 相关口径说明）。
    它是可选项：检索不可用时不注入，SQL 生成照常工作（知识缺失不等于口径缺失，
    结构化口径始终来自 definition）。
    """
    subset = schema_subset(definition.tables)
    required = _required_columns(definition.name)
    required_block = (
        f"必须包含的列（别名必须完全一致）：{', '.join(required)}"
        if required
        else "必须包含的列：按口径公式输出指标列"
    )
    knowledge_block = _knowledge_block(knowledge)
    return f"""你是制造数据平台的 SQL 生成器（{SQL_ROLE_MARKER}）。把用户问题和查询意图翻译成一条 SQLite SQL。

只输出 JSON：{{"sql": "<SELECT 语句>"}}

本次查询指标：{definition.label}（{definition.name}）
口径公式：{definition.formula}
口径说明：{definition.caliber_note}
SQL 提示：{definition.sql_hint}
{required_block}

相关表（本指标只涉及这些表）：
{subset}

{knowledge_block}

{_HARD_RULES}

{_FEW_SHOT}"""


def check_scope(sql: str, intent: AskIntent) -> str | None:
    """过滤条件完整性：意图里有的过滤维度，SQL 必须用对应的占位符过滤。

    背景（真实模型评测发现）：追问"按产线分呢"时意图和参数都是 L3，
    但模型偶尔生成不带产线条件的 SQL，结果变成全部产线 —— 查询范围悄悄变大，
    而且不会报错。这类错误只能靠确定性检查拦，不能指望模型每次都记得。
    """
    names = set(PLACEHOLDER_RE.findall(sql))
    if intent.line and "line" not in names:
        return f"意图指定了产线 {intent.line}，但 SQL 没有产线过滤条件，必须加上 l.code = :line"
    if intent.product and "product" not in names:
        return f"意图指定了产品 {intent.product}，但 SQL 没有产品过滤条件，必须加上对应占位符 :product"
    return None


def missing_columns(rows: list[dict], metric: str) -> list[str]:
    """输出列契约：结果首行必须含该指标约定的列。"""
    required = _required_columns(metric)
    if not rows or not required:
        return []
    return [c for c in required if c not in rows[0]]


class Text2SQLFailed(LLMError):
    """自纠错轮次用尽仍未产出可执行 SQL。上层降级到确定性查询。"""


@dataclass
class SQLResult:
    sql: str          # 改写后的安全 SQL（含强制 LIMIT）
    params: dict      # 代码注入的参数（不含任何模型提供的值）
    rows: list[dict]  # 执行结果
    attempts: int     # 额外自纠错轮次（0 = 一次成功）


def build_sql_messages(
    question: str,
    intent: AskIntent,
    feedback: str | None,
    definition: MetricDefinition,
    knowledge: list[Hit] | None = None,
) -> list[dict]:
    user = f"问题：{question}\n意图：{intent.model_dump_json(exclude_none=True)}"
    if feedback:
        user += f"\n\n上一轮 SQL 失败，原因：{feedback}\n请修正后重新输出。"
    return [
        {"role": "system", "content": build_sql_system_prompt(definition, knowledge)},
        {"role": "user", "content": user},
    ]


def generate_and_execute(
    db: Session,
    provider: LLMProvider,
    question: str,
    intent: AskIntent,
    definition: MetricDefinition | None = None,
    *,
    max_fix_rounds: int | None = None,
    retriever=None,
    sleep=None,
) -> SQLResult:
    """生成 -> 校验 -> 执行 的自纠错主循环。

    retriever 提供检索到的知识片段，一次检索复用于所有自纠错轮次 ——
    知识不随 SQL 报错而变化，每轮重检索只是浪费。retriever 异常时退回
    "无知识"路径（结构化口径仍在 definition 里），SQL 生成不被检索故障拖垮。
    """
    if definition is None:
        definition = get_metric(intent.metric)
    if definition is None:
        raise Text2SQLFailed(f"指标 {intent.metric} 不在口径库中")

    knowledge: list[Hit] = []
    if retriever is not None:
        try:
            knowledge = retriever.context_for_metric(question, definition)
        except Exception:
            knowledge = []  # 检索降级不影响主链路

    rounds = config.T2S_MAX_FIX_ROUNDS if max_fix_rounds is None else max_fix_rounds
    last_error = "未知错误"

    for attempt in range(rounds + 1):
        # 传输层失败（网络/超时）走指数退避；语义失败走自纠错
        data = retry_with_backoff(
            lambda: provider.chat_json(
                build_sql_messages(
                    question,
                    intent,
                    None if attempt == 0 else last_error,
                    definition,
                    knowledge,
                ),
                model=config.LLM_MODEL_SQL,
            ),
            retries=config.LLM_MAX_RETRIES,
            base_delay=config.LLM_BACKOFF_BASE_SECONDS,
            sleep=sleep if sleep is not None else time.sleep,
        )

        sql = data.get("sql") if isinstance(data, dict) else None
        if not isinstance(sql, str) or not sql.strip():
            last_error = "输出缺少非空的 sql 字段"
            continue

        try:
            guarded = check_and_rewrite(sql)
        except SQLGuardError as exc:
            last_error = f"安全校验未通过：{exc}"
            continue

        scope_error = check_scope(guarded, intent)
        if scope_error:
            last_error = scope_error
            continue

        try:
            params = build_params(guarded, intent)
        except ParamError as exc:
            last_error = f"参数问题：{exc}"
            continue

        try:
            rows = execute_sql(db, guarded, params)
        except RuntimeError as exc:
            last_error = str(exc)
            continue

        absent = missing_columns(rows, intent.metric)
        if absent:
            last_error = (
                f"结果缺少必须包含的列: {', '.join(absent)}；"
                f"请输出这些列并使用完全一致的别名: {', '.join(_required_columns(intent.metric))}"
            )
            continue

        return SQLResult(sql=guarded, params=params, rows=rows, attempts=attempt)

    raise Text2SQLFailed(f"自纠错 {rounds} 轮后仍未成功，最后错误：{last_error}")
