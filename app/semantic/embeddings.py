"""Embedding Provider：与 LLM Provider 同款的可插拔模式。

- HashEmbedding：离线确定性兜底（bigram 词包 → 稳定哈希桶 → L2 归一化）。
  它没有语义能力，而且不同词可能哈希到同一维（桶碰撞），算出来的"相似度"
  是噪声 —— 所以离线模式下检索器不走向量这一路（semantic=False），
  只用字面检索。配了真实向量服务后才有语义召回。
- OpenAIEmbeddingProvider：真实 /embeddings 接口（智谱、阿里有兼容端点；
  DeepSeek 没有 embeddings 接口，不要把对话模型的地址和 key 填进来）。

可用性设计（检索不能因为向量服务挂了而整体不可用，但降级必须可见）：
- 启动时探测一次：真实接口不通 → 整个进程生命周期内退回离线向量，原因写入状态
- 运行中失败：连续失败达到阈值后熔断一段时间，期间调用直接抛 EmbeddingUnavailable，
  不再每次请求都去等一个挂掉的服务（超时可达 20 秒）
- 调用方（检索器）捕获 EmbeddingUnavailable 后本次只做字面检索
- embedding_status() 如实反映：用的是哪种向量、当前是否处于降级、原因是什么

注意：Hash 与真实 embedding 的向量空间不兼容 —— 索引重建时必须用同一个
provider（get_embeddings() 的单例保证这一点）。
"""

import hashlib
import json
import threading
import time
from typing import Protocol

import httpx

from app import config
from app.semantic.bm25 import tokenize


class EmbeddingUnavailable(RuntimeError):
    """向量服务本次调用不可用：熔断打开、传输失败、HTTP 错误或响应格式异常。"""


class EmbeddingProvider(Protocol):
    semantic: bool  # True = 真实语义向量；False = 离线词面向量（不参与相似度排序）

    def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class HashEmbedding:
    """确定性词包哈希向量。用 md5 做稳定哈希（内置 hash() 每进程随机化）。

    保留它是为了"没有任何向量服务时接口仍然可用"，不指望它召回语义近邻：
    "报废率"和"废品率"不会因此相近。配了真实的 embedding 接口后换成
    OpenAIEmbeddingProvider，检索器代码不变。
    """

    DIMS = 1024
    semantic = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.DIMS
        for token in tokenize(text):
            digest = hashlib.md5(token.encode("utf-8")).hexdigest()
            bucket = int(digest[:8], 16) % self.DIMS
            vec[bucket] += 1.0
        norm = sum(v * v for v in vec) ** 0.5
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec


class OpenAIEmbeddingProvider:
    semantic = True

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 20.0,
        *,
        failure_threshold: int = 3,
        cooldown_seconds: float = 60.0,
        clock=time.monotonic,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._client = httpx.Client(timeout=timeout)
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._opened_at: float | None = None  # 熔断打开的时刻；None = 未打开
        self.last_error: str | None = None

    @property
    def circuit_open(self) -> bool:
        with self._lock:
            return self._opened_at is not None and (
                self._clock() - self._opened_at < self.cooldown_seconds
            )

    def embed(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            if self._opened_at is not None:
                if self._clock() - self._opened_at < self.cooldown_seconds:
                    raise EmbeddingUnavailable(
                        f"embedding 熔断打开中（连续失败 {self._consecutive_failures} 次）：{self.last_error}"
                    )
                self._opened_at = None  # 冷却期满：放行这一次调用做试探
        try:
            vectors = self._post(texts)
        except EmbeddingUnavailable as exc:
            with self._lock:
                self._consecutive_failures += 1
                self.last_error = str(exc)[:300]
                if self._consecutive_failures >= self.failure_threshold:
                    self._opened_at = self._clock()
            raise
        with self._lock:
            self._consecutive_failures = 0
            self.last_error = None
        return vectors

    def _post(self, texts: list[str]) -> list[list[float]]:
        try:
            resp = self._client.post(
                f"{self.base_url}/embeddings",
                json={"model": self.model, "input": texts},
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
        except httpx.HTTPError as exc:
            raise EmbeddingUnavailable(f"embedding transport error: {exc}") from exc
        if resp.status_code >= 400:
            # 常见：404 = 这家没有 embeddings 接口；401 = key 无效；429 = 限流
            raise EmbeddingUnavailable(f"embedding http {resp.status_code}: {resp.text[:200]}")
        try:
            data = json.loads(resp.text)["data"]
            # 接口可能不按输入顺序返回，按 index 排序
            data = sorted(data, key=lambda item: item.get("index", 0))
            vectors = [item["embedding"] for item in data]
            if len(vectors) != len(texts) or not all(
                isinstance(v, list) and v and all(isinstance(x, (int, float)) for x in v)
                for v in vectors
            ):
                raise ValueError("返回的向量数量或格式与输入不符")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise EmbeddingUnavailable(f"embedding 响应格式异常: {exc}") from exc
        return vectors


_provider: EmbeddingProvider | None = None
_last_error: str | None = None
_lock = threading.Lock()


def _real_configured() -> bool:
    return bool(config.EMBEDDING_BASE_URL and config.EMBEDDING_API_KEY and config.EMBEDDING_MODEL)


def get_embeddings() -> EmbeddingProvider:
    """单例工厂。

    只有单独配置了 EMBEDDING_* 才用真实接口。真实接口在首次调用（启动探测）失败时
    退回离线向量并记录原因，由 embedding_status() 暴露出来。
    """
    global _provider, _last_error
    if _provider is not None:
        return _provider
    with _lock:
        if _provider is not None:
            return _provider
        if _real_configured():
            real = OpenAIEmbeddingProvider(
                base_url=config.EMBEDDING_BASE_URL,
                api_key=config.EMBEDDING_API_KEY,
                model=config.EMBEDDING_MODEL,
            )
            try:
                real.embed(["连接测试"])
                _provider = real
                return _provider
            except EmbeddingUnavailable as exc:
                _last_error = f"已配置向量服务但启动探测失败，已退回离线字面检索：{str(exc)[:300]}"
        else:
            _last_error = "未配置 EMBEDDING_BASE_URL / EMBEDDING_API_KEY / EMBEDDING_MODEL，使用离线字面检索"
        _provider = HashEmbedding()
    return _provider


def reset_embeddings() -> None:
    """清掉单例（测试切换配置用）。生产代码不要调用。"""
    global _provider, _last_error
    with _lock:
        _provider = None
        _last_error = None


def embed_query(provider: EmbeddingProvider, text: str) -> list[float] | None:
    """取查询向量。离线向量或向量服务本次不可用时返回 None，调用方只做字面检索。"""
    if not provider.semantic:
        return None
    try:
        return provider.embed([text])[0]
    except EmbeddingUnavailable:
        return None


def embedding_status() -> dict:
    """当前向量模式：给接口/前端/评测报告标注"向量检索是不是真实的语义向量、现在是否可用"。"""
    provider = get_embeddings()
    real = provider.semantic
    # 配了真实向量服务但当前用不上 = 降级中：熔断打开，或最近一次调用失败
    # （例如建索引那一刻失败，此后本进程只做字面检索）。
    # 离线模式本来就是字面检索，不算降级。
    circuit_open = getattr(provider, "circuit_open", False)
    last_error = getattr(provider, "last_error", None)
    return {
        "mode": type(provider).__name__,
        "semantic": real,
        "degraded": real and (circuit_open or last_error is not None),
        "circuit_open": real and circuit_open,
        "note": _last_error or last_error,
    }
