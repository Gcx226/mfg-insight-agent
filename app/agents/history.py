"""对话记忆：短期窗口 + 摘要压缩。

分层（面试点"记忆怎么存怎么忘"）：
- 短期：保留最近 MAX_HISTORY 轮的原始问答（给叙述模型做上下文）
- 压缩：超过窗口后，最旧的几轮用 LLM 摘要成一条（失败降级为截断标记）
- 长期（跨会话画像）：不在 M5 范围，接口位置留在 SessionStore

注意：这层记忆只影响"叙述连贯性"，不影响查询正确性 —— 查询上下文
（上一轮意图）走的是 intent merge，那是确定性路径。两层职责分开。
"""

import time

from app import config
from app.llm.backoff import RetriesExhausted, retry_with_backoff
from app.llm.provider import LLMError, LLMProvider

MAX_HISTORY = 5          # 超过即触发压缩
KEEP_RECENT = 3          # 压缩后保留的最近轮数
SUMMARY_ROLE_MARKER = "对话摘要器"

SUMMARY_SYSTEM_PROMPT = f"""你是{SUMMARY_ROLE_MARKER}。把多轮生产数据问答压缩成 1~2 句摘要，
保留：用户关心的指标、产线、时间范围。只输出摘要本身。"""


def summarize_history(provider: LLMProvider, entries: list[dict], *, sleep=None) -> str:
    text = "\n".join(
        f"问：{e.get('question', '')}；答：{str(e.get('answer', ''))[:80]}" for e in entries
    )
    messages = [
        {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
        {"role": "user", "content": text},
    ]

    def _once() -> str:
        content = provider.chat(messages)
        if not content or not content.strip():
            raise LLMError("empty summary")
        return content.strip()

    return retry_with_backoff(
        _once,
        retries=config.LLM_MAX_RETRIES,
        base_delay=config.LLM_BACKOFF_BASE_SECONDS,
        sleep=sleep if sleep is not None else time.sleep,
    )


def append_history(
    provider: LLMProvider, history: list[dict], question: str, answer: str
) -> list[dict]:
    """追加一轮问答；超窗口则压缩最旧条目（LLM 摘要，失败降级截断）。"""
    new_history = [*history, {"question": question, "answer": answer}]
    if len(new_history) <= MAX_HISTORY:
        return new_history

    old, keep = new_history[:-KEEP_RECENT], new_history[-KEEP_RECENT:]
    try:
        summary = summarize_history(provider, old)
    except (LLMError, RetriesExhausted):
        summary = "（此前对话已截断）"
    return [{"question": "", "answer": f"[摘要] {summary}"}] + keep


def recent_for_narration(history: list[dict], n: int = 2) -> list[dict]:
    """给叙述模型的最近 n 轮（排除摘要行之外的旧内容）。"""
    return history[-n:]
