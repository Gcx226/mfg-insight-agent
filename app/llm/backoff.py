"""重试与指数退避。

为什么要有抖动（jitter）：并发重试若共享固定间隔会形成"重试风暴"，
加随机抖动把重试在时间上摊开 —— 这是八股"超时重试"在生产里的真实形态。

sleep 可注入：测试里传 sleep=lambda s: None，测试就不用等真实时间。
"""

import random
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


class RetriesExhausted(Exception):
    """重试次数用尽仍未成功，携带最后一次异常。"""


def retry_with_backoff(
    fn: Callable[[], T],
    *,
    retries: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
) -> T:
    """执行 fn，失败则指数退避重试。

    delay(n) = min(max_delay, base_delay * 2^n) * (1 + jitter)
    """
    rng = rng or random.Random()
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 —— 重试层不知道上层会抛什么
            last_exc = exc
            if attempt == retries:
                break
            delay = min(max_delay, base_delay * (2**attempt))
            delay *= 1 + 0.2 * rng.random()  # 0~20% 抖动
            sleep(delay)
    assert last_exc is not None
    raise RetriesExhausted(
        f"failed after {retries + 1} attempts"
    ) from last_exc
