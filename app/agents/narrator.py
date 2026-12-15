"""结论叙述层：LLM 基于查询结果生成自然语言结论，失败时降级到确定性模板。

防幻觉规则写进 system prompt（只准用结果里的数字），但 prompt 不是硬保证 ——
真正的防线是：叙述发生在查询之后，数字源头只有 rows（模型拿不到别的数据）。
这是"生成式组件放在管道末段"的架构意义。
"""

import time

from app import config
from app.agents.intent import AskIntent
from app.llm.backoff import RetriesExhausted, retry_with_backoff
from app.llm.provider import LLMError, LLMProvider

# 喂给叙述模型的行数上限：上下文控制（token 成本 + 注意力稀释）
MAX_ROWS_FOR_NARRATION = 60

NARRATOR_SYSTEM_PROMPT = """你是制造数据平台的分析结论生成器。只基于用户提供的查询结果作答。

规则：
1. 禁止编造数字：所有数字必须来自查询结果，一个都不能多
2. 结果为空就明确说"没有查到数据"，不要给任何分析
3. 有时间序列时指出首末对比趋势；涉及良率时明确口径（直通率 vs 含返工）
4. 3~5 句话以内，直接给结论，不要客套"""


def narrate_with_llm(
    provider: LLMProvider,
    question: str,
    intent: AskIntent,
    rows: list[dict],
    history: list[dict] | None = None,
    *,
    sleep=None,
) -> str:
    shown = rows[:MAX_ROWS_FOR_NARRATION]
    user = (
        f"问题：{question}\n"
        f"查询意图：{intent.model_dump_json(exclude_none=True)}\n"
        f"查询结果（共 {len(rows)} 行，以下最多展示 {len(shown)} 行）：\n{shown}"
    )
    if history:
        # 短期记忆：最近几轮问答给叙述提供连贯上下文
        for turn in history:
            q = turn.get("question", "")
            a = str(turn.get("answer", ""))[:120]
            label = f"问：{q}" if q else "（更早，已摘要）"
            user += f"\n最近对话 - {label} 答：{a}"
    messages = [
        {"role": "system", "content": NARRATOR_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]

    def _once() -> str:
        content = provider.chat(messages)
        if not content or not content.strip():
            raise LLMError("empty narration")
        return content.strip()

    return retry_with_backoff(
        _once,
        retries=config.LLM_MAX_RETRIES,
        base_delay=config.LLM_BACKOFF_BASE_SECONDS,
        sleep=sleep if sleep is not None else time.sleep,
    )


def template_narrate(question: str, intent: AskIntent, rows: list[dict]) -> str:
    """LLM 叙述失败时的确定性兜底：只陈述事实，不做生成。"""
    if not rows:
        return "没有查到数据。"
    cols = list(rows[0].keys())
    first, last = rows[0], rows[-1]
    return (
        f"查询返回 {len(rows)} 行（列：{', '.join(cols)}）。\n"
        f"首行：{first}\n末行：{last}\n"
        f"（叙述模型暂不可用，以上为原始结果）"
    )


def compose_answer(
    provider: LLMProvider,
    question: str,
    intent: AskIntent,
    rows: list[dict],
    history: list[dict] | None = None,
) -> str:
    """主路径 LLM 叙述，异常降级模板 —— 单一职责的容错组合。"""
    try:
        return narrate_with_llm(provider, question, intent, rows, history=history)
    except (LLMError, RetriesExhausted):
        return template_narrate(question, intent, rows)
