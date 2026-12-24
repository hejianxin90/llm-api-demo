import asyncio
from contextlib import asynccontextmanager
from app.core.config import settings
from app.core.metrics import (
    LLM_CONCURRENCY_IN_PROGRESS,
    LLM_CONCURRENCY_WAIT_TIMEOUTS,
)


class ConcurrencyLimitTimeout(Exception):
    """等待 LLM 并发许可超时。"""


class LLMConcurrencyLimiter:
    """限制当前进程内同时执行的 LLM 请求数量。"""

    def __init__(self, max_concurrency: int, wait_timeout: float):
        if max_concurrency < 1:
            raise ValueError("max_concurrency 必须大于或等于 1")

        if wait_timeout <= 0:
            raise ValueError("wait_timeout 必须大于 0")

        self.max_concurrency = max_concurrency
        self.wait_timeout = wait_timeout
        self._semaphore = asyncio.Semaphore(max_concurrency)

    @asynccontextmanager
    async def acquire(self):
        acquired = False

        try:
            try:
                await asyncio.wait_for(
                    self._semaphore.acquire(),
                    timeout=self.wait_timeout,
                )
                acquired = True

                LLM_CONCURRENCY_IN_PROGRESS.inc()

            except TimeoutError as exc:
                LLM_CONCURRENCY_WAIT_TIMEOUTS.inc()

                raise ConcurrencyLimitTimeout("LLM 并发请求已满，请稍后重试") from exc

            yield

        finally:
            if acquired:
                LLM_CONCURRENCY_IN_PROGRESS.dec()
                self._semaphore.release()


llm_concurrency_limiter = LLMConcurrencyLimiter(
    max_concurrency=settings.llm_max_concurrency,
    wait_timeout=settings.llm_concurrency_wait_timeout,
)
