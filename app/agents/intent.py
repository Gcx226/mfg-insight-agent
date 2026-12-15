"""意图抽取：把自然语言问题变成结构化查询意图（AskIntent）。

三条工程原则（每条都是面试题）：
1. **不让模型做日期算术**：模型只输出 preset（"last_7_days"），
   具体日期由代码按"今天"解析 —— 模型算日期必出错，规则代码不会。
2. **校验即重试**：模型输出先过 pydantic 校验，不合格当作一次失败进退避重试，
   而不是把脏数据放进管道。
3. **多轮靠合并不靠记忆**：每轮独立抽取，再与上一轮意图 merge。
   "按产线分呢"这种指代，靠 merge 继承 line/日期，比把整个对话历史塞回
   模型稳定得多、也便宜得多（上下文越短越准越省）。
"""

from datetime import date, timedelta
import time as _time

from pydantic import BaseModel, Field

from app import config
from app.llm.backoff import retry_with_backoff
from app.llm.provider import LLMError, LLMProvider
from app.semantic.catalog import catalog_names, metric_vocab_for_prompt

# 知识问答的判定指引：catalog 里 knowledge 是"一类问题"的路由标签，
# 不是可查询指标。模型要从候选里选它 —— 即使问题里带着指标名。
_KNOWLEDGE_HINT = """- 用户问定义、口径区别、规则、为什么、怎么处理（如"良率怎么算""返工件算不算合格""报废怎么判定"）时选 knowledge，走知识问答；即使问题里出现了指标名也不要选那个指标
- 用户要查具体数值（带产线/时间/"多少"）时选指标，不选 knowledge"""

class AskIntent(BaseModel):
    """一次提问的查询意图。所有字段可空 —— 空的部分由 merge 继承上一轮。"""

    # metric 缺省 unknown：模型漏输出指标时走 merge 继承而不是直接爆炸
    metric: str = Field(default="unknown", description="要查的指标")
    start: date | None = None
    end: date | None = None
    preset: str | None = Field(
        default=None,
        description="相对时间：today/yesterday/last_7_days/last_30_days",
    )
    line: str | None = Field(default=None, description="产线编码，如 L3")
    # "全部产线"必须显式表达，不能靠 line 留空：
    # 留空 = 本轮没提产线（追问时继承上一轮），而"全部产线"= 明确清除产线过滤。
    # 两者语义相反，混用会导致 "L3 良率 -> 全部产线良率" 仍然过滤 L3。
    all_lines: bool = Field(
        default=False, description="用户明确要求全部/所有产线（不按产线过滤）"
    )
    product: str | None = None
    group_by: str | None = Field(
        default=None, description="分组维度：date/line/shift/product"
    )
    confidence: float = Field(default=1.0, ge=0, le=1)


def build_intent_system_prompt(candidates: list[str] | None = None) -> str:
    """意图抽取 system prompt。candidates 为检索召回的候选指标（+knowledge 路由常驻）。

    candidates=None 给全量词表（测试/无检索环境用）；给了就只列候选 ——
    候选不是硬闸：模型仍可输出候选外但词表内的指标（校验按全量 catalog），
    检索漏召回时不会把正确答案一起锁死。
    """
    vocab = metric_vocab_for_prompt(candidates)

    def allowed(name: str) -> bool:
        """候选 prompt 里不许再硬编码非候选指标名 —— 否则召回白做。"""
        return candidates is None or name in candidates

    # "注意"区逐条按候选裁剪。全量路径（candidates=None）文案与旧版一致。
    yield_rules: list[str] = []
    if allowed("yield_with_rework") and allowed("fpy"):
        yield_rules.append(
            '- "良率"默认指 yield_with_rework（公司默认口径）；用户说"直通率/一次合格率/一次通过率"用 fpy'
        )
    elif allowed("yield_with_rework"):
        yield_rules.append('- "良率"默认指 yield_with_rework（公司默认口径）')
    elif allowed("fpy"):
        yield_rules.append('- 用户说"直通率/一次合格率/一次通过率"用 fpy')
    if allowed("yield"):
        yield_rules.append(
            '- 用户说"合格率/质量怎么样"这类没指明口径的，输出 yield（系统会反问澄清）'
        )
    resolved_hints = "".join(f"- {rule}\n" for rule in yield_rules)

    candidate_note = (
        "\n- 上面 metric 只列了与本问题相关的候选，从候选里选；"
        "若都不合适可选词表外的登记指标，但不要臆造指标名"
        if candidates is not None else ""
    )
    return f"""你是制造数据平台的查询意图解析器。把用户的问题解析成 JSON，字段：
- metric: {vocab}
- preset: 相对时间，只能是 today / yesterday / last_7_days / last_30_days。用户说"上周/最近一周"用 last_7_days；说"上个月/最近一个月/近 30 天"用 last_30_days。禁止自己换算具体日期。
- 光说"最近"而没带天数（如"最近有什么异常"）不等于 last_7_days：preset/start/end 全部留 null，由系统默认窗口处理；只有"最近一周/近 7 天"才用 last_7_days
- start/end: 用户说了明确日期或时间范围才填（YYYY-MM-DD），否则留 null。例如"2020年初"填 2020-01-01 到 2020-03-31，"2026 年 12 月"填 2026-12-01 到 2026-12-31。用户只说了月和日、没说年份时，年份按"今天"所在年份。
- line: 产线编码。可选：L1(SMT-1)/L2(SMT-2)/L3(组装线)/L4(包装线)。用户没提产线就填 null
- all_lines: 用户明确说"全部产线/所有产线/各产线/每条产线/不分产线"时填 true，并且 line 填 null。没提就填 false
- group_by: date/line/shift/product，用户没说分组就填 null
- confidence: 0~1 的把握度

注意：
{resolved_hints}{_KNOWLEDGE_HINT}{candidate_note}
- 如果是追问（比如"按产线分呢"），只输出本轮新增的信息，其余字段填 null
- 只输出 JSON，不要任何解释"""


INTENT_SYSTEM_PROMPT = build_intent_system_prompt()

# 模型可能把"全部产线"写进 line 字段的各种写法 —— 统一归一化为 all_lines
_ALL_LINE_SENTINELS = {"all", "*", "全部", "所有", "all_lines", "any"}


def build_messages(
    question: str,
    previous: AskIntent | None = None,
    today: date | None = None,
    candidates: list[str] | None = None,
) -> list[dict]:
    """构建意图抽取消息。

    today 必须告诉模型：用户说"12 月 5 号"不带年份时，模型不知道今年是哪年，
    会凭训练数据的印象猜一个（实测猜成 2024 年）。日期算术仍然由代码做，
    模型只负责把"今天"和用户说的日期对上。

    candidates 来自检索召回；为 None 时用全量词表。
    """
    lines: list[str] = []
    if today is not None:
        lines.append(f"（今天日期：{today.isoformat()}）")
    if previous is not None:
        lines.append(f"（当前查询上下文：{previous.model_dump_json(exclude_none=True)}）")
    # 问题放在最后一行：Mock 按最后一行取问题文本
    lines.append(question)
    user = "\n".join(lines)
    return [
        {
            "role": "system",
            "content": (
                INTENT_SYSTEM_PROMPT
                if candidates is None
                else build_intent_system_prompt(candidates)
            ),
        },
        {"role": "user", "content": user},
    ]


def validate_intent(data: dict) -> AskIntent:
    """模型输出 -> AskIntent。metric 词表来自口径知识库，不在词表一律打回（校验即重试）。
    模型漏写 metric 时按 unknown 处理（交给 merge 继承），不算脏输出。"""
    allowed = set(catalog_names()) | {"unknown"}
    metric = data.get("metric") or "unknown"
    if metric not in allowed:
        raise LLMError(f"invalid metric: {metric!r}")
    cleaned = {**data, "metric": metric}
    # "全部产线"归一化：不管模型怎么写，都落成 all_lines=True + line=None
    raw_line = cleaned.get("line")
    if isinstance(raw_line, str) and raw_line.strip().lower() in _ALL_LINE_SENTINELS:
        cleaned["line"] = None
        cleaned["all_lines"] = True
    return AskIntent.model_validate(cleaned)


def extract_intent(
    provider: LLMProvider,
    question: str,
    previous: AskIntent | None = None,
    *,
    today: date | None = None,
    candidates: list[str] | None = None,
    retries: int | None = None,
    sleep=None,
) -> AskIntent:
    """抽取 + 校验 + 退避重试。网络错 / 返回脏 JSON / 校验失败都触发重试。

    candidates 是检索召回的候选指标，只影响 prompt 长度，不影响校验范围。
    """
    prompt_messages = build_messages(question, previous, today, candidates)

    def _once() -> AskIntent:
        return validate_intent(provider.chat_json(prompt_messages))

    return retry_with_backoff(
        _once,
        retries=config.LLM_MAX_RETRIES if retries is None else retries,
        base_delay=config.LLM_BACKOFF_BASE_SECONDS,
        sleep=sleep if sleep is not None else _time.sleep,
    )


def merge_intent(current: AskIntent, previous: AskIntent | None) -> AskIntent:
    """多轮合并：本轮为 None 的字段继承上一轮；本轮有值则覆盖。

    注意 preset 特殊处理：本轮有 preset 时忽略上一轮的日期（"上周呢"应整体换窗口）。
    """
    if previous is None:
        return current

    merged = current.model_copy()
    if merged.start is None and merged.preset is None:
        merged.start = previous.start
    if merged.end is None and merged.preset is None:
        merged.end = previous.end
    if merged.metric == "unknown":
        merged.metric = previous.metric
    # 产线范围：三种情况必须分清 ——
    #   本轮点名产线      -> 用本轮（缩小/切换范围）
    #   本轮明确全部产线  -> 清除上一轮过滤（扩大范围），绝不继承
    #   本轮没提产线      -> 继承上一轮
    if merged.all_lines:
        merged.line = None
    elif merged.line is None:
        merged.line = previous.line
    if merged.product is None:
        merged.product = previous.product
    if merged.group_by is None:
        merged.group_by = previous.group_by
    return merged


def resolve_dates(intent: AskIntent, today: date) -> AskIntent:
    """preset -> 具体日期。规则代码做日期算术，模型不做。"""
    preset = intent.preset
    if preset is None:
        return intent
    resolved = intent.model_copy()
    if preset == "today":
        resolved.start = resolved.end = today
    elif preset == "yesterday":
        y = today - timedelta(days=1)
        resolved.start = resolved.end = y
    elif preset == "last_7_days":
        resolved.end = today
        resolved.start = today - timedelta(days=6)
    elif preset == "last_30_days":
        resolved.end = today
        resolved.start = today - timedelta(days=29)
    else:
        # 词表外的 preset 是模型自由发挥，直接视为无效，交给上层澄清
        raise LLMError(f"unknown preset: {preset!r}")
    resolved.preset = None
    return resolved
