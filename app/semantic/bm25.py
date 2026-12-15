"""纯 Python BM25（零依赖），中文用字符 bigram 分词。

为什么自己写：口径库只有十几条文档，引一个全文引擎（SQLite FTS / Whoosh）
属于过度设计；BM25 核心不到 60 行，还能让每一行都被讲清楚。
真实规模（千级指标）换 SQLite FTS5 或 ES，接口不变。
"""

import math
import re
from collections import Counter

# 连续中文段 → bigram；英文/数字 → 整词（小写）
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_WORD = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    text = text.lower()
    tokens: list[str] = []
    for run in _CJK_RUN.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    tokens.extend(_ASCII_WORD.findall(text))
    return tokens


class BM25Index:
    """Okapi BM25。k1=1.5, b=0.75（标准参数）。"""

    def __init__(self, docs: list[list[str]]):
        self._n = len(docs)
        self._tf = [Counter(d) for d in docs]
        self._doc_len = [len(d) for d in docs]
        self._avgdl = (sum(self._doc_len) / self._n) if self._n else 0.0
        self._df: Counter = Counter()
        for d in docs:
            self._df.update(set(d))

    def score(self, query_tokens: list[str], doc_idx: int) -> float:
        k1, b = 1.5, 0.75
        total = 0.0
        dl = self._doc_len[doc_idx] or 1
        for term in query_tokens:
            tf = self._tf[doc_idx].get(term, 0)
            if tf == 0:
                continue
            df = self._df.get(term, 0)
            idf = math.log((self._n - df + 0.5) / (df + 0.5) + 1)
            total += (
                idf
                * tf
                * (k1 + 1)
                / (tf + k1 * (1 - b + b * dl / max(self._avgdl, 1e-9)))
            )
        return total

    def search(self, query_tokens: list[str], k: int) -> list[tuple[int, float]]:
        scored = [
            (i, self.score(query_tokens, i)) for i in range(self._n)
        ]
        scored = [x for x in scored if x[1] > 0]
        scored.sort(key=lambda x: (-x[1], x[0]))
        return scored[:k]
