"""知识检索器：指标定义 + 知识文档 放进同一个索引做混合检索。

与 retrieval.py（口径查询接口用的检索器）的关系：本模块是主流程使用的检索器，
指标定义和业务文档统一召回，调用方按 kind 取用。主流程在三处使用它：

1. 意图识别前召回候选指标（metric_candidates）：模型从候选里选，不再看全量词表
2. SQL 生成时注入知识（context_for_metric）：口径说明 + 涉及表的数据字典
3. 知识问答路线（search + has_evidence）：检索知识库，带出处回答

检索流程：
  BM25（字面）+ 向量（语义）-> RRF 按排名融合 -> 指标别名精确命中加权

关于向量一路的实际情况（必须如实说明）：
- 只有配置了 EMBEDDING_* 且服务可用才是真实的语义向量
- 离线哈希向量没有语义能力，不同词还会哈希到同一维（桶碰撞）产生假邻居，
  所以离线模式下不走向量这一路，结果只来自字面匹配
- 向量服务运行中失败时，当次查询自动只做字面检索（embed_query 返回 None）
- embedding_status() 可以查到当前用的是哪一种、是否处于降级
"""

import math
import threading
from dataclasses import dataclass, replace

from app.semantic.bm25 import BM25Index, tokenize
from app.semantic.catalog import (
    CATALOG,
    ROUTE_LABELS,
    MetricDefinition,
    get_metric,
    mentions_metric,
)
from app.semantic.embeddings import (
    EmbeddingProvider,
    EmbeddingUnavailable,
    embed_query,
    get_embeddings,
)
from app.semantic.knowledge import KNOWLEDGE

RRF_K = 60
CANDIDATES = 12
# 知识问答的证据门槛：标题与问题有词面交集，或 BM25 原始分足够高。
# 光靠 has_evidence（lexical>0）不够 —— "设备稼动率怎么算"会因"设备"二字
# 命中"报废率异常的处理步骤"（讲设备参数排查），拿它回答稼动率就是幻觉。
STRONG_LEXICAL = 5.0
# 维度表：用法已由 SQL 硬规则写明（产线 l.code = :line），它们的数据字典
# 对 SQL 生成没有增量信息，不占知识注入的名额
DIMENSION_TABLES = frozenset({"lines", "products"})


@dataclass(frozen=True)
class Hit:
    kind: str            # "metric" | "doc"
    id: str              # 指标名或文档 id
    title: str
    text: str
    score: float         # 融合得分，只用于排序，不是可解释的置信度
    category: str = ""   # 文档分类（口径说明/数据字典/...）
    metric: str | None = None  # 文档关联的指标（指标类命中即自身）
    lexical: float = 0.0      # BM25 原始分：> 0 表示问题和内容有共同的词
    similarity: float = 0.0   # 向量余弦；离线模式下恒为 0


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _metric_text(m: MetricDefinition) -> str:
    return " ".join(
        p for p in (m.label, " ".join(m.aliases), m.formula, m.caliber_note, m.sql_hint) if p
    )


class KnowledgeRetriever:
    def __init__(self, embeddings: EmbeddingProvider | None = None,
                 metrics: tuple[MetricDefinition, ...] = CATALOG,
                 docs: tuple = KNOWLEDGE):
        self._metrics = [m for m in metrics if m.name not in ROUTE_LABELS]
        self._metrics_by_name = {m.name: m for m in self._metrics}
        self._docs = list(docs)
        self._entries: list[Hit] = []
        for m in self._metrics:
            self._entries.append(
                Hit("metric", m.name, m.label, _metric_text(m), 0.0, metric=m.name)
            )
        for d in self._docs:
            self._entries.append(
                Hit("doc", d.id, d.title, d.text, 0.0, category=d.category,
                    metric=d.metrics[0] if d.metrics else None)
            )
        # 索引用"标题 + 分类 + 正文"，出处展示用 Hit 里的标题和正文
        index_texts = [
            e.text if e.kind == "metric" else " ".join([e.title, e.category, e.text])
            for e in self._entries
        ]
        self._index = BM25Index([tokenize(t) for t in index_texts])
        self._emb = embeddings or get_embeddings()
        self._vectors = self._build_vectors(index_texts)

    def _build_vectors(self, texts: list[str]) -> list[list[float]]:
        """建索引向量。

        离线向量不建（它不参与排序）；真实向量服务在建索引这一刻不可用，
        则本实例不启用向量一路 —— 索引向量和查询向量必须来自同一个服务，
        缺一半就不能做相似度比较，只做字面检索。
        """
        if not self._emb.semantic:
            return []
        try:
            return self._emb.embed(texts)
        except EmbeddingUnavailable:
            return []

    # ---------------- 基础检索 ----------------

    def search(self, query: str, k: int = 4, kinds: tuple[str, ...] = ("metric", "doc")) -> list[Hit]:
        allowed = [i for i, e in enumerate(self._entries) if e.kind in kinds]
        if not allowed:
            return []
        allowed_set = set(allowed)

        lexical = {
            i: s for i, s in self._index.search(tokenize(query), k=len(self._entries))
            if i in allowed_set
        }
        vec_ranked: list[tuple[int, float]] = []
        q_vec = embed_query(self._emb, query) if self._vectors else None
        if q_vec is not None:
            scored = sorted(
                ((i, _cosine(q_vec, self._vectors[i])) for i in allowed),
                key=lambda x: (-x[1], x[0]),
            )
            vec_ranked = [(i, s) for i, s in scored if s > 0][:CANDIDATES]

        # RRF：只比排名，不比两路各自的分数量纲
        fused: dict[int, float] = {}
        for rank, (i, _) in enumerate(sorted(lexical.items(), key=lambda x: (-x[1], x[0]))[:CANDIDATES]):
            fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
        for rank, (i, _) in enumerate(vec_ranked):
            fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)

        # 加权：问题里直接出现了指标的名称或别名
        for i in fused:
            e = self._entries[i]
            if e.kind == "metric" and mentions_metric(self._metrics_by_name[e.id], query):
                fused[i] *= 3.0

        similarity = dict(vec_ranked)
        ranked = sorted(fused.items(), key=lambda x: (-x[1], x[0]))
        hits = [
            replace(self._entries[i], score=round(score, 4),
                    lexical=round(lexical.get(i, 0.0), 4), similarity=round(similarity.get(i, 0.0), 4))
            for i, score in ranked
        ]
        return hits[:k]

    def has_evidence(self, hit: Hit) -> bool:
        """这条命中有没有真实依据。

        字面有共同的词即算；真实向量模式下，字面不重叠但语义相近也算。
        离线模式没有语义信号，字面不重叠就是"检索不到"。
        """
        return hit.lexical > 0 or (self._emb.semantic and hit.similarity > 0)

    @staticmethod
    def title_overlaps(hit: Hit, query: str) -> bool:
        """标题与问题是否有词面交集 —— 主题相关的廉价强信号。"""
        return bool(set(tokenize(hit.title)) & set(tokenize(query)))

    def evidence_for_question(self, query: str, k: int = 4) -> list[Hit]:
        """知识问答用：筛出足以支撑回答的文档片段。

        比 has_evidence 严格：泛泛的单词重合（如"设备"）不算证据，
        必须标题主题相关或字面分强到足以确认主题。检索不到返回空列表，
        由调用方明说"知识库没有"，而不是让模型拿弱证据编答案。
        """
        hits = self.search(query, k=k, kinds=("doc",))
        return [
            h for h in hits
            if self.has_evidence(h)
            and (self.title_overlaps(h, query) or h.lexical >= STRONG_LEXICAL)
        ]

    def top_metrics(self, query: str, k: int = 4) -> list[tuple[MetricDefinition, float]]:
        return [
            (self._metrics_by_name[h.id], h.score)
            for h in self.search(query, k=k, kinds=("metric",))
        ]

    # ---------------- 主流程接线点 ----------------

    def metric_candidates(self, query: str, k: int = 4) -> list[str]:
        """意图识别用的候选指标：检索召回 + 问题里直接点名的指标（确定性保底）。

        保底的原因：候选召回错了不该直接变成答错 —— 用户明确说了「直通率」，
        即使检索没召回，直通率也必须在候选里。
        """
        names = [h.id for h in self.search(query, k=k, kinds=("metric",))]
        for m in self._metrics:
            if m.name not in names and mentions_metric(m, query):
                names.append(m.name)
        return names

    def context_for_metric(self, question: str, definition: MetricDefinition, k: int = 4) -> list[Hit]:
        """SQL 生成用的知识：指标涉及表的数据字典（确定性注入）+ 与问题最相关的口径说明（检索）。

        数据字典只取该指标涉及的表 —— 和 schema 路由同一个原则：
        无关表不进提示词，不然路由省下的注意力又被知识注入还回去。
        """
        table_ids = [f"dd-{t}" for t in definition.tables if t not in DIMENSION_TABLES]
        chosen: list[Hit] = [
            replace(self._entries[i], score=1.0)
            for i, e in enumerate(self._entries)
            if e.id in table_ids
        ]
        query = " ".join([question, definition.label, definition.caliber_note])
        for hit in self.search(query, k=len(self._docs), kinds=("doc",)):
            if hit.category == "数据字典" or any(c.id == hit.id for c in chosen):
                continue
            chosen.append(hit)
            if len(chosen) >= k:
                break
        return chosen[:k]

    def docs_for_metric(self, metric: str, k: int = 2) -> list[Hit]:
        """按指标取相关知识：优先关联该指标的文档，数量不够再用指标描述去检索补齐。"""
        linked = [
            Hit("doc", d.id, d.title, d.text, 1.0, d.category,
                d.metrics[0] if d.metrics else None)
            for d in self._docs
            if metric in d.metrics
        ]
        if len(linked) >= k:
            return linked[:k]
        definition = get_metric(metric)
        extra: list[Hit] = []
        if definition is not None:
            for hit in self.search(_metric_text(definition), k=k + len(linked), kinds=("doc",)):
                if all(hit.id != existing.id for existing in linked):
                    extra.append(hit)
        return (linked + extra)[:k]


_retriever: KnowledgeRetriever | None = None
_lock = threading.Lock()


def get_knowledge_retriever() -> KnowledgeRetriever:
    global _retriever
    if _retriever is None:
        with _lock:
            if _retriever is None:
                _retriever = KnowledgeRetriever()
    return _retriever


def reset_knowledge_retriever() -> None:
    """清掉单例（测试切换配置用）。"""
    global _retriever
    with _lock:
        _retriever = None
