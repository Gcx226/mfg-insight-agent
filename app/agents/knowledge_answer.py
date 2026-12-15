"""知识问答路线：检索知识库 -> 带出处回答（不是查数据，不生成 SQL）。

和 Text2SQL 路线的边界：
- 数据查询（"L3 最近一周的良率"）：意图->口径闸门->SQL->表格->叙述
- 知识问答（"良率怎么算""返工件算不算合格"）：意图=mknowledge->检索文档->带出处回答

两条纪律（都是"LLM 只做判断、代码做校验"的落地）：
1. 出处校验：模型返回的 sources 必须全部属于本次提供的资料 id —— 编造出处
   视为脏输出，触发重试；重试仍失败就退回知识库原文摘录，不让它自由发挥。
2. 检索不到明说没有：没有可用证据时不调 LLM（调了也只会编），直接返回
   "知识库没有相关资料"的文案，sources 为空。

Mock 与真实 provider 走同一个 chat_json 边界，按 system 里的标记路由，
所以这条路线在没有 API key 时也能端到端测试。
"""

from app.llm.backoff import RetriesExhausted, retry_with_backoff
from app.llm.provider import LLMError, LLMProvider
from app.semantic.knowledge_retrieval import Hit

# Mock 按 system 里的标记路由，全项目唯一：意图 prompt 的指引里也会提到
# "知识问答"四个字，标记必须比它更具体，否则意图调用被误判成知识问答。
KNOWLEDGE_ROLE_MARKER = "知识问答助手"
NO_EVIDENCE_ANSWER = (
    "知识库里没有找到能回答这个问题的资料。"
    "目前收录的是指标口径、数据表字段含义、异常处理和查询规范相关内容；"
    "如果是新口径，请联系数据治理登记后再问。"
)
FALLBACK_PREFIX = "（模型回答暂不可用，以下为知识库原文摘录）"


def build_knowledge_messages(question: str, evidence: list[Hit]) -> list[dict]:
    """知识问答 prompt。资料带 id 给出，模型只能从这些 id 里选出处。"""
    refs = "\n".join(
        f"[{h.id}] {h.title}（{h.category}）\n{h.text}" for h in evidence
    )
    ids = "、".join(h.id for h in evidence)
    system = f"""你是制造数据平台的{KNOWLEDGE_ROLE_MARKER}。
只回答业务知识问题（定义、规则、口径区别、处理方法），不生成 SQL、不查数据。

严格约束：
1. 只能依据下面"参考资料"里的内容回答，不得补充资料外的信息
2. 输出的 sources 只能是这些资料 id：{ids}
3. 资料只有部分内容时也照实回答并说明哪部分没覆盖，但必须引用最接近的资料 id；sources 返回空数组只用于"没有任何参考资料"的情况（那种情况不会调用你）
4. 只输出 JSON：{{"answer": "<回答>", "sources": ["资料id", ...]}}

参考资料：
{refs}"""
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": question},
    ]


def _validate(data: object, allowed_ids: set[str]) -> tuple[str, list[str]]:
    """出处集合校验：模型编造 id、格式不对、无出处却给了答案都算脏输出。"""
    if not isinstance(data, dict):
        raise LLMError("知识问答输出不是 JSON 对象")
    answer = data.get("answer")
    sources = data.get("sources")
    if not isinstance(answer, str) or not answer.strip():
        raise LLMError("知识问答输出缺少 answer")
    if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
        raise LLMError("知识问答输出 sources 不是字符串数组")
    unknown = [s for s in sources if s not in allowed_ids]
    if unknown:
        raise LLMError(f"知识问答引用了未提供出处: {unknown}")
    if sources and not answer.strip():
        raise LLMError("有出处却没有回答内容")
    # 走到这里说明检索到了资料：回答必须带出处。空 sources 只允许在
    # answer_knowledge 的无证据分支产生，不能由模型"'资料不足'所以不引用"绕过。
    if not sources:
        raise LLMError("有参考资料却没有给出处（空 sources 只用于检索不到时）")
    return answer.strip(), sources


def answer_knowledge(
    provider: LLMProvider,
    question: str,
    evidence: list[Hit],
    *,
    retries: int | None = None,
    sleep=None,
) -> dict:
    """检索不到 -> 明说没有；检索到 -> LLM 带出处回答（出处校验 + 重试 + 摘录兜底）。

    返回 {"answer": str, "sources": [str], "evidence": [Hit], "degraded": bool}
    degraded=True 表示走了原文摘录兜底（模型输出不可用），前端可标注。
    """
    if not evidence:
        return {
            "answer": NO_EVIDENCE_ANSWER,
            "sources": [],
            "evidence": [],
            "degraded": False,
        }

    messages = build_knowledge_messages(question, evidence)
    allowed = {h.id for h in evidence}

    def _once() -> tuple[str, list[str]]:
        return _validate(provider.chat_json(messages), allowed)

    try:
        answer, sources = retry_with_backoff(
            _once,
            retries=2 if retries is None else retries,
            base_delay=0.05,
            sleep=sleep if sleep is not None else (lambda _: None),
        )
        return {
            "answer": answer,
            "sources": sources,
            "evidence": evidence,
            "degraded": False,
        }
    except RetriesExhausted:
        # 模型输出连续不合规：退回原文摘录。出处用实际提供的全部资料，
        # 不编造、不挑拣 —— 读者知道这段话来自哪些文档。
        excerpt = "\n\n".join(f"【{h.title}】{h.text}" for h in evidence)
        return {
            "answer": FALLBACK_PREFIX + "\n" + excerpt,
            "sources": [h.id for h in evidence],
            "evidence": evidence,
            "degraded": True,
        }
