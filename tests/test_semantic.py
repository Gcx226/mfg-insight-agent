"""语义层测试：分词 / BM25 / 混合检索 / 口径状态机 / schema 路由。"""

from app.semantic.bm25 import BM25Index, tokenize
from app.semantic.catalog import (
    MetricDefinition,
    catalog_names,
    get_metric,
    metric_vocab_for_prompt,
)
from app.semantic.embeddings import HashEmbedding
from app.semantic.retrieval import MetricRetriever
from app.semantic.schema_route import ALL_TABLES, schema_subset


def _retriever() -> MetricRetriever:
    return MetricRetriever(embeddings=HashEmbedding())


# ---- 分词 ----

def test_tokenize_chinese_bigrams():
    tokens = tokenize("良率含返工")
    assert "良率" in tokens and "返工" in tokens
    assert "率含" in tokens  # bigram


def test_tokenize_ascii_words():
    assert "wip" in tokenize("WIP 是多少")
    assert "fpy" in tokenize("查一下 FPY")


def test_tokenize_mixed():
    tokens = tokenize("L3 的直通率")
    assert "l3" in tokens
    # 连续中文段按 bigram 切（检索端查询与文档用同一分词器，所以能对上）
    assert "直通" in tokens and "通率" in tokens


# ---- BM25 ----

def test_bm25_ranks_relevant_doc_first():
    docs = [
        tokenize("直通率 一次合格率 qualified input"),
        tokenize("在制品 wip 快照 存量"),
        tokenize("产量 投入 production"),
    ]
    index = BM25Index(docs)
    ranked = index.search(tokenize("直通率"), k=2)
    assert ranked[0][0] == 0


def test_bm25_no_match_returns_empty():
    index = BM25Index([tokenize("产量 投入")])
    assert index.search(tokenize("天气"), k=3) == []


# ---- Hash embedding ----

def test_hash_embedding_deterministic_and_normalized():
    emb = HashEmbedding()
    a, b = emb.embed(["直通率 良率", "直通率 良率"])
    assert a == b
    norm = sum(v * v for v in a) ** 0.5
    assert abs(norm - 1.0) < 1e-6


# ---- 混合检索 ----

def test_retrieval_finds_fpy_by_label():
    top = _retriever().top("直通率怎么算")
    assert top is not None and top[0].name == "fpy"


def test_retrieval_finds_yield_with_rework_by_phrase():
    top = _retriever().top("含返工的良率")
    assert top is not None and top[0].name == "yield_with_rework"


def test_retrieval_wip_by_english_alias():
    top = _retriever().top("现在 WIP 多少")
    assert top is not None and top[0].name == "wip"


def test_retrieval_ambiguous_yield_for_vague_query():
    """"合格率"没指明口径 -> 命中歧义条目 yield（管道据此反问）。"""
    top = _retriever().top("合格率")
    assert top is not None and top[0].name == "yield"
    assert top[0].ambiguous


def test_retrieval_returns_multiple_with_scores():
    """多命中 + 降序：用真实能命中多条的查询，不靠离线哈希的桶碰撞凑数。

    "良率"字面只匹配良率一个指标（其余靠哈希碰撞才凑得出 3 条，而离线
    向量已不参与排序）。"良率 返工"在良率/报废率/直通率的说明文本里都有，
    是真正有依据的多命中用例。
    """
    results = _retriever().search("良率 返工", k=3)
    assert len(results) == 3
    scores = [s for _, s in results]
    assert scores == sorted(scores, reverse=True)


def test_retrieval_single_true_hit_for_narrow_query():
    """窄查询只返回真命中 —— 假邻居不得靠碰撞混入。"""
    results = _retriever().search("良率", k=3)
    assert len(results) == 1
    assert results[0][0].name == "yield_with_rework"


def test_retrieval_semantic_neighbor_via_formula_text():
    """查询词与 formula/说明文本匹配（BM25+向量融合的意义）。"""
    top = _retriever().top("报废的比例 scrap")
    assert top is not None and top[0].name == "scrap_rate"


# ---- 口径状态机 ----

def test_catalog_states_present():
    """三种特殊状态都必须存在（演示路径可复现）。"""
    assert get_metric("yield").ambiguous
    assert not get_metric("delivery_rate").registered
    assert get_metric("anomaly").enabled  # M5 起异常检测已上线


def test_metric_vocab_covers_all_catalog():
    vocab = metric_vocab_for_prompt()
    for name in catalog_names():
        assert name in vocab
    assert "unknown" in vocab


# ---- schema 路由 ----

def test_schema_subset_only_relevant_tables():
    text = schema_subset(("production_records", "lines", "rework_results"))
    assert "production_records" in text
    assert "rework_results" in text
    assert "wip_snapshots" not in text
    assert "work_orders" not in text


def test_schema_subset_empty_tables():
    assert schema_subset(()) == ""


def test_all_tables_covered_by_guard_whitelist():
    """路由定义的表集合必须与 guard 白名单一致（安全边界对齐）。"""
    from app.text2sql.guard import ALLOWED_TABLES

    assert set(ALL_TABLES) == ALLOWED_TABLES
