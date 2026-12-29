import asyncio

import httpx
import pytest
from openai import APITimeoutError, RateLimitError, InternalServerError

from app.services.retry import run_with_retry, run_with_retry_sync


@pytest.mark.asyncio
async def test_retry_succeeds_after_timeout(monkeypatch):
    calls = 0
    retry_count = 0
    timeout_count = 0

    async def operation():
        nonlocal calls
        calls += 1

        if calls == 1:
            raise APITimeoutError(
                request=httpx.Request(
                    method="POST",
                    url="https://api.deepseek.com/chat/completions",
                )
            )

        return "ok"

    def on_retry(exc):
        nonlocal retry_count
        retry_count += 1

    def on_timeout():
        nonlocal timeout_count
        timeout_count += 1

    async def no_sleep(delay):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    result = await run_with_retry(
        operation,
        max_retries=2,
        base_delay=0.1,
        max_delay=1.0,
        on_retry=on_retry,
        on_timeout=on_timeout,
    )

    assert result == "ok"
    assert calls == 2
    assert retry_count == 1
    assert timeout_count == 1


@pytest.mark.asyncio
async def test_retry_succeeds_after_rate_limit(monkeypatch):
    calls = 0

    async def operation():
        nonlocal calls
        calls += 1

        if calls == 1:
            raise RateLimitError(
                message="rate limited",
                response=httpx.Response(
                    429,
                    request=httpx.Request("POST", "https://example.com"),
                ),
                body=None,
            )

        return "ok"

    async def no_sleep(delay):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    result = await run_with_retry(
        operation,
        max_retries=2,
        base_delay=0.1,
        max_delay=1.0,
    )

    assert result == "ok"
    assert calls == 2


@pytest.mark.asyncio
async def test_retry_succeeds_after_server_error(monkeypatch):
    calls = 0

    async def operation():
        nonlocal calls
        calls += 1

        if calls == 1:
            raise InternalServerError(
                message="server error",
                response=httpx.Response(
                    500,
                    request=httpx.Request("POST", "https://example.com"),
                ),
                body=None,
            )

        return "ok"

    async def no_sleep(delay):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    result = await run_with_retry(
        operation,
        max_retries=2,
        base_delay=0.1,
        max_delay=1.0,
    )

    assert result == "ok"
    assert calls == 2


@pytest.mark.asyncio
async def test_non_retryable_error_is_not_retried():
    calls = 0

    async def operation():
        nonlocal calls
        calls += 1
        raise ValueError("invalid request")

    with pytest.raises(ValueError):
        await run_with_retry(
            operation,
            max_retries=2,
            base_delay=0.1,
            max_delay=1.0,
        )

    assert calls == 1


@pytest.mark.asyncio
async def test_retry_exhausted_calls_final_failure(monkeypatch):
    calls = 0
    failures = 0

    async def operation():
        nonlocal calls
        calls += 1
        raise APITimeoutError(
            request=httpx.Request(
                method="POST",
                url="https://api.deepseek.com/chat/completions",
            )
        )

    def on_final_failure():
        nonlocal failures
        failures += 1

    async def no_sleep(delay):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    with pytest.raises(APITimeoutError):
        await run_with_retry(
            operation,
            max_retries=2,
            base_delay=0.1,
            max_delay=1.0,
            on_final_failure=on_final_failure,
        )

    assert calls == 3
    assert failures == 1


@pytest.mark.asyncio
async def test_retry_delay_uses_exponential_backoff(monkeypatch):
    calls = 0
    delays = []

    async def operation():
        nonlocal calls
        calls += 1
        if calls <= 3:
            raise APITimeoutError(
                request=httpx.Request(
                    method="POST",
                    url="https://api.deepseek.com/chat/completions",
                )
            )
        return "ok"

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    result = await run_with_retry(
        operation,
        max_retries=3,
        base_delay=0.5,
        max_delay=2.0,
    )

    assert result == "ok"
    assert delays == [0.5, 1.0, 2.0]


@pytest.mark.asyncio
async def test_cancelled_error_is_not_retried():
    calls = 0

    async def operation():
        nonlocal calls
        calls += 1
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await run_with_retry(
            operation,
            max_retries=2,
            base_delay=0.1,
            max_delay=1.0,
        )

    assert calls == 1

import pytest
import httpx
from openai import APITimeoutError

from app.services.retry import run_with_retry
from app.core.metrics import (
    LLM_REQUEST_RETRIES,
    LLM_REQUEST_TIMEOUTS,
    LLM_REQUEST_FAILURES,
)


@pytest.mark.asyncio
async def test_retry_metrics_are_incremented():
    model = "retry-test-model"

    before_retry = LLM_REQUEST_RETRIES.labels(model=model)._value.get()
    before_timeout = LLM_REQUEST_TIMEOUTS.labels(model=model)._value.get()
    before_failure = LLM_REQUEST_FAILURES.labels(model=model)._value.get()

    async def operation():
        raise APITimeoutError(
            request=httpx.Request(
                "POST",
                "https://api.deepseek.com/chat/completions",
            )
        )

    with pytest.raises(APITimeoutError):
        await run_with_retry(
            operation,
            max_retries=2,
            base_delay=0,
            max_delay=0,
            on_retry=lambda exc: LLM_REQUEST_RETRIES.labels(model=model).inc(),
            on_timeout=lambda: LLM_REQUEST_TIMEOUTS.labels(model=model).inc(),
            on_final_failure=lambda: LLM_REQUEST_FAILURES.labels(model=model).inc(),
        )

    assert LLM_REQUEST_RETRIES.labels(model=model)._value.get() - before_retry == 2
    assert LLM_REQUEST_TIMEOUTS.labels(model=model)._value.get() - before_timeout == 3
    assert LLM_REQUEST_FAILURES.labels(model=model)._value.get() - before_failure == 1

def test_sync_retry_succeeds_after_timeout(monkeypatch):
    calls = 0
    retries = 0
    timeouts = 0

    def operation():
        nonlocal calls
        calls += 1

        if calls == 1:
            raise APITimeoutError(
                request=httpx.Request(
                    "POST",
                    "https://api.deepseek.com/chat/completions",
                )
            )

        return "ok"

    def on_retry(exc):
        nonlocal retries
        retries += 1

    def on_timeout():
        nonlocal timeouts
        timeouts += 1

    monkeypatch.setattr("app.services.retry.time.sleep", lambda delay: None)

    result = run_with_retry_sync(
        operation,
        max_retries=2,
        base_delay=0.1,
        max_delay=1.0,
        on_retry=on_retry,
        on_timeout=on_timeout,
    )

    assert result == "ok"
    assert calls == 2
    assert retries == 1
    assert timeouts == 1


def test_sync_non_retryable_error_is_not_retried():
    calls = 0

    def operation():
        nonlocal calls
        calls += 1
        raise ValueError("invalid request")

    with pytest.raises(ValueError):
        run_with_retry_sync(
            operation,
            max_retries=2,
            base_delay=0.1,
            max_delay=1.0,
        )

    assert calls == 1


def test_sync_retry_exhausted_calls_final_failure(monkeypatch):
    calls = 0
    retries = 0
    timeouts = 0
    failures = 0

    def operation():
        nonlocal calls
        calls += 1
        raise APITimeoutError(
            request=httpx.Request(
                "POST",
                "https://api.deepseek.com/chat/completions",
            )
        )

    def on_retry(exc):
        nonlocal retries
        retries += 1

    def on_timeout():
        nonlocal timeouts
        timeouts += 1

    def on_final_failure():
        nonlocal failures
        failures += 1

    monkeypatch.setattr("app.services.retry.time.sleep", lambda delay: None)

    with pytest.raises(APITimeoutError):
        run_with_retry_sync(
            operation,
            max_retries=2,
            base_delay=0.1,
            max_delay=1.0,
            on_retry=on_retry,
            on_timeout=on_timeout,
            on_final_failure=on_final_failure,
        )

    assert calls == 3
    assert retries == 2
    assert timeouts == 3
    assert failures == 1

@pytest.mark.asyncio
async def test_async_retry_unreachable_guard():
    """max_retries 为负数时循环不执行，触发防御性 RuntimeError。"""

    async def operation():
        pytest.fail("负数重试次数不应执行 operation")

    with pytest.raises(
        RuntimeError,
        match="不可达的重试执行分支",
    ):
        await run_with_retry(
            operation,
            max_retries=-1,
            base_delay=0.1,
            max_delay=1.0,
        )


def test_sync_retry_unreachable_guard():
    """同步重试次数为负数时，触发防御性 RuntimeError。"""

    def operation():
        pytest.fail("负数重试次数不应执行 operation")

    with pytest.raises(
        RuntimeError,
        match="不可达的同步重试执行分支",
    ):
        run_with_retry_sync(
            operation,
            max_retries=-1,
            base_delay=0.1,
            max_delay=1.0,
        )