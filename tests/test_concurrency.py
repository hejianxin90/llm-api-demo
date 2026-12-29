import asyncio

import pytest

from app.services.concurrency import (
    ConcurrencyLimitTimeout,
    LLMConcurrencyLimiter,
)


@pytest.mark.asyncio
async def test_concurrency_limit():
    """同时执行的任务数量不能超过并发上限。"""

    limiter = LLMConcurrencyLimiter(
        max_concurrency=2,
        wait_timeout=1,
    )

    active = 0
    max_active = 0

    async def worker():
        nonlocal active, max_active

        async with limiter.acquire():
            active += 1
            max_active = max(max_active, active)

            await asyncio.sleep(0.05)

            active -= 1

    await asyncio.gather(*(worker() for _ in range(6)))

    assert max_active == 2
    assert active == 0


@pytest.mark.asyncio
async def test_wait_timeout():
    """许可被占满后，等待超时应抛出专用异常。"""

    limiter = LLMConcurrencyLimiter(
        max_concurrency=1,
        wait_timeout=0.05,
    )

    async with limiter.acquire():
        with pytest.raises(ConcurrencyLimitTimeout):
            async with limiter.acquire():
                pass


@pytest.mark.asyncio
async def test_permit_released_after_exception():
    """任务发生异常后，许可必须释放。"""

    limiter = LLMConcurrencyLimiter(
        max_concurrency=1,
        wait_timeout=0.1,
    )

    with pytest.raises(ValueError):
        async with limiter.acquire():
            raise ValueError("模拟请求异常")

    # 如果许可没有释放，这里会等待超时
    async with limiter.acquire():
        assert True


@pytest.mark.asyncio
async def test_permit_released_after_cancellation():
    """任务被取消后，许可必须释放。"""

    limiter = LLMConcurrencyLimiter(
        max_concurrency=1,
        wait_timeout=0.1,
    )

    entered = asyncio.Event()

    async def worker():
        async with limiter.acquire():
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(worker())

    await entered.wait()

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    # 取消后应该能立即重新获取许可
    async with limiter.acquire():
        assert True


@pytest.mark.parametrize(
    ("max_concurrency", "wait_timeout", "message"),
    [
        (0, 1, "max_concurrency 必须大于或等于 1"),
        (1, 0, "wait_timeout 必须大于 0"),
    ],
)
def test_concurrency_limiter_rejects_invalid_configuration(
    max_concurrency,
    wait_timeout,
    message,
):
    """并发上限和等待超时必须是有效正数。"""
    with pytest.raises(ValueError, match=message):
        LLMConcurrencyLimiter(
            max_concurrency=max_concurrency,
            wait_timeout=wait_timeout,
        )
