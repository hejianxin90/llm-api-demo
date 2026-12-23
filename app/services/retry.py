import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar
import time
import httpx
from openai import (
    APIConnectionError,
    APITimeoutError,
    RateLimitError,
    InternalServerError,
)



logger = logging.getLogger(__name__)

T = TypeVar("T")


RETRYABLE_EXCEPTIONS = (
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    InternalServerError,
    httpx.TimeoutException,
    httpx.NetworkError,
)


async def run_with_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int,
    base_delay: float,
    max_delay: float,
    on_retry: Callable[[Exception], None] | None = None,
    on_timeout: Callable[[], None] | None = None,
    on_final_failure: Callable[[], None] | None = None,
) -> T:
    """执行异步操作，遇到指定的临时错误时有限重试。"""

    for attempt in range(max_retries + 1):
        try:
            return await operation()

        except asyncio.CancelledError:
            # 客户端断开或任务取消时，必须立即向上层传播。
            raise

        except RETRYABLE_EXCEPTIONS as exc:
            if isinstance(
                exc,
                (APITimeoutError, httpx.TimeoutException),
            ):
                if on_timeout:
                    on_timeout()

            if attempt >= max_retries:
                if on_final_failure:
                    on_final_failure()
                raise

            if on_retry:
                on_retry(exc)

            delay = min(
                base_delay * (2**attempt),
                max_delay,
            )

            logger.warning(
                "LLM 请求遇到临时错误，将进行重试；"
                "attempt=%s，max_retries=%s，delay=%s，error_type=%s",
                attempt + 1,
                max_retries,
                delay,
                type(exc).__name__,
            )

            await asyncio.sleep(delay)

    raise RuntimeError("不可达的重试执行分支")

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def run_with_retry_sync(
    operation: Callable[[], T],
    *,
    max_retries: int,
    base_delay: float,
    max_delay: float,
    on_retry: Callable[[Exception], None] | None = None,
    on_timeout: Callable[[], None] | None = None,
    on_final_failure: Callable[[], None] | None = None,
) -> T:
    for attempt in range(max_retries + 1):
        try:
            return operation()
        except RETRYABLE_EXCEPTIONS as exc:
            if isinstance(exc, (APITimeoutError, httpx.TimeoutException)):
                if on_timeout:
                    on_timeout()

            if attempt >= max_retries:
                if on_final_failure:
                    on_final_failure()
                raise

            if on_retry:
                on_retry(exc)

            delay = min(base_delay * (2 ** attempt), max_delay)
            logger.warning(
                "同步 LLM 请求遇到临时错误，将进行重试；"
                "attempt=%s，max_retries=%s，delay=%s，error_type=%s",
                attempt + 1,
                max_retries,
                delay,
                type(exc).__name__,
            )
            time.sleep(delay)

    raise RuntimeError("不可达的同步重试执行分支")