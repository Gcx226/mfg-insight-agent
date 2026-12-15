"""口径库检索接口：给前端 / 数据治理 / 评测用的"指标口径查询"。

这个端点让语义层可被独立访问：不用走 /ask 就能问
"这个指标有没有登记口径、公式是什么、涉及哪些表"。

向量服务不可用时这里不会报错：检索自动退回纯字面匹配，
是否处于降级由 /status 如实说明 —— 调用方要知道自己拿到的是不是语义检索的结果。
"""

from fastapi import APIRouter, Depends, Query

from app.semantic.embeddings import embedding_status
from app.semantic.retrieval import MetricRetriever, get_retriever

router = APIRouter(prefix="/api/v1/semantic", tags=["semantic"])


@router.get("/status")
def status() -> dict:
    """向量检索状态：模式 / 是否语义向量 / 是否降级 / 原因。"""
    return embedding_status()


@router.get("/search")
def search(
    q: str = Query(min_length=1, max_length=200, description="指标名/别名/口径描述"),
    k: int = Query(default=3, ge=1, le=10),
    retriever: MetricRetriever = Depends(get_retriever),
) -> list[dict]:
    """混合检索（BM25+向量+RRF+rerank）指标口径库。"""
    results = retriever.search(q, k)
    return [
        {
            "name": m.name,
            "label": m.label,
            "formula": m.formula,
            "caliber_note": m.caliber_note,
            "tables": list(m.tables),
            "ambiguous": m.ambiguous,
            "registered": m.registered,
            "enabled": m.enabled,
            "score": round(score, 4),
        }
        for m, score in results
    ]


@router.get("/catalog")
def catalog() -> list[dict]:
    """全量口径目录（数据治理视图）。"""
    from app.semantic.catalog import catalog_all

    return [
        {
            "name": m.name,
            "label": m.label,
            "aliases": list(m.aliases),
            "formula": m.formula,
            "tables": list(m.tables),
            "registered": m.registered,
            "enabled": m.enabled,
            "ambiguous": m.ambiguous,
        }
        for m in catalog_all()
    ]
