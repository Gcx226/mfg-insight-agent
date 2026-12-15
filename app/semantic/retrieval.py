"""指标口径检索：BM25 + 向量混合 → RRF 融合 → 别名精确 rerank。

混合检索的意义（面试点）：
- BM25 抓词面精确命中（"直通率"直接命中 fpy 条目的 label）
- 向量抓语义近邻（"质量情况怎么样"和合格率系列条目相近）
- 两路各自 top-k，用 RRF（Reciprocal Rank Fusion）合并 —— 不比分数绝对值
  只比排名，天然免疫两路分数量纲不同
- rerank：query 里精确出现 label/alias 的条目加倍权（轻量 rerank；
  真实规模上 bge-reranker 之类的 cross-encoder，接口位置不变）

管道内的使用方式（诚实分工）：
- 主路径按 intent.metric 从 catalog 直取（确定性，O(1)）
- 本检索器服务于口径查询 API（/api/v1/semantic/search）
- 主流程（意图候选召回 / SQL 知识注入 / 知识问答）用的是
  knowledge_retrieval.KnowledgeRetriever（指标 + 业务文档统一检索）
"""

import threading

from app.semantic.bm25 import BM25Index, tokenize
from app.semantic.catalog import MetricDefinition, mentions_metric, queryable_metrics
from app.semantic.embeddings import (
    EmbeddingProvider,
    EmbeddingUnavailable,
    embed_query,
    get_embeddings,
)

RRF_K = 60  # RRF 常数：排名越靠前贡献越大，60 是社区默认值
CANDIDATES = 10


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class MetricRetriever:
    def __init__(self, embeddings: EmbeddingProvider | None = None):
        # 只索引可查询的指标：knowledge 这类路由标签不是指标，不参与口径检索
        self._catalog = queryable_metrics()
        docs = [self._doc_text(m) for m in self._catalog]
        self._index = BM25Index([tokenize(d) for d in docs])
        self._emb = embeddings or get_embeddings()
        # 离线哈希向量没有语义能力且有桶碰撞噪声，不参与排序（见 embeddings.py）。
        # 真实向量服务在建索引这一刻不可用，则本实例只做字面检索。
        self._doc_vecs: list[list[float]] = []
        if self._emb.semantic:
            try:
                self._doc_vecs = self._emb.embed(docs)
            except EmbeddingUnavailable:
                self._doc_vecs = []

    @staticmethod
    def _doc_text(m: MetricDefinition) -> str:
        return " ".join(
            part
            for part in (
                m.label,
                " ".join(m.aliases),
                m.formula,
                m.caliber_note,
                m.sql_hint,
            )
            if part
        )

    def search(self, query: str, k: int = 3) -> list[tuple[MetricDefinition, float]]:
        q_tokens = tokenize(query)
        bm25_ranked = self._index.search(q_tokens, k=CANDIDATES)
        # 向量服务本次不可用或索引未建成时 q_vec 为 None：只做字面检索，接口不报错
        q_vec = embed_query(self._emb, query) if self._doc_vecs else None
        vec_ranked: list[tuple[int, float]] = []
        if q_vec is not None:
            vec_scores = [(i, _cosine(q_vec, dv)) for i, dv in enumerate(self._doc_vecs)]
            vec_ranked = sorted(
                (x for x in vec_scores if x[1] > 0), key=lambda x: -x[1]
            )[:CANDIDATES]

        # RRF 融合：score = Σ 1 / (RRF_K + rank)
        fused: dict[int, float] = {}
        for rank, (idx, _) in enumerate(bm25_ranked):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (RRF_K + rank + 1)
        for rank, (idx, _) in enumerate(vec_ranked):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (RRF_K + rank + 1)

        # 轻量 rerank：字面命中（label/alias 出现在 query 里）加倍权
        for idx in fused:
            if mentions_metric(self._catalog[idx], query):
                fused[idx] *= 3.0

        ranked = sorted(fused.items(), key=lambda x: (-x[1], x[0]))
        return [(self._catalog[i], s) for i, s in ranked[:k]]

    def top(self, query: str) -> tuple[MetricDefinition, float] | None:
        results = self.search(query, k=1)
        return results[0] if results else None


_retriever: MetricRetriever | None = None
_lock = threading.Lock()


def get_retriever() -> MetricRetriever:
    """进程内单例（embedding 索引构建一次）。测试直接 new MetricRetriever(HashEmbedding())。"""
    global _retriever
    if _retriever is None:
        with _lock:
            if _retriever is None:
                _retriever = MetricRetriever()
    return _retriever


def reset_retriever() -> None:
    """清掉单例（测试切换配置用）。"""
    global _retriever
    with _lock:
        _retriever = None
