
import pytest

from app.core.config import settings

from unittest.mock import AsyncMock, patch

import pytest
from redis.exceptions import RedisError

from app.middleware.rate_limit import (
    enforce_rate_limit,
    RateLimitExceeded,
    RateLimitBackendUnavailable,
    RateLimitConfigurationError,
)


@pytest.mark.asyncio
async def test_rate_limit_allows_request():
    """额度内的请求应该正常通过。"""

    with patch(
        "app.middleware.rate_limit.redis_client.eval",
        new_callable=AsyncMock,
        return_value=[1, 60],
    ) as mock_eval:
        await enforce_rate_limit("127.0.0.1", "chat")

    mock_eval.assert_awaited_once()

    args = mock_eval.await_args.args
    assert args[1] == 1
    assert args[2] == "rate_limit:chat:127.0.0.1"
    assert args[3] == 60


@pytest.mark.asyncio
async def test_rate_limit_rejects_excess_requests():
    """超过配置额度时应该抛出限流异常。"""

    with (
        patch(
            "app.middleware.rate_limit.settings.rate_limit_requests",
            20,
        ),
        patch(
            "app.middleware.rate_limit.redis_client.eval",
            new_callable=AsyncMock,
            return_value=[21, 35],
        ),
        patch(
            "app.middleware.rate_limit.RATE_LIMIT_REJECTIONS.labels"
        ) as mock_metric,
    ):
        with pytest.raises(RateLimitExceeded) as exc_info:
            await enforce_rate_limit("127.0.0.1", "chat")

    assert exc_info.value.retry_after == 35
    mock_metric.assert_called_once_with(endpoint="chat")


@pytest.mark.asyncio
async def test_rate_limit_redis_error():
    """Redis 不可用时应该拒绝请求，而不是放行。"""

    with (
        patch(
            "app.middleware.rate_limit.redis_client.eval",
            new_callable=AsyncMock,
            side_effect=RedisError("Redis unavailable"),
        ),
        patch(
            "app.middleware.rate_limit.RATE_LIMIT_BACKEND_ERRORS.labels"
        ) as mock_metric,
    ):
        with pytest.raises(RateLimitBackendUnavailable):
            await enforce_rate_limit("127.0.0.1", "chat")

    mock_metric.assert_called_once_with(endpoint="chat")


@pytest.mark.asyncio
async def test_rate_limit_can_be_disabled():
    """关闭限流后不应该访问 Redis。"""

    with (
        patch(
            "app.middleware.rate_limit.settings.rate_limit_enabled",
            False,
        ),
        patch(
            "app.middleware.rate_limit.redis_client.eval",
            new_callable=AsyncMock,
        ) as mock_eval,
    ):
        await enforce_rate_limit("127.0.0.1", "chat")

    mock_eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_rate_limit_requires_client_ip():
    """没有客户端 IP 时不能使用一个公共限流 Key。"""

    with pytest.raises(Exception) as exc_info:
        await enforce_rate_limit(None, "chat")

    assert exc_info.value.__class__.__name__ == "RateLimitConfigurationError"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requests", "window"),
    [
        (0, 60),
        (10, 0),
    ],
)
async def test_enforce_rate_limit_rejects_invalid_configuration(
    monkeypatch,
    requests,
    window,
):
    """请求数或限流窗口小于 1 时，拒绝执行限流检查。"""
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_requests", requests)
    monkeypatch.setattr(settings, "rate_limit_window", window)

    with pytest.raises(
        RateLimitConfigurationError,
        match="限流配置必须大于 0",
    ):
        await enforce_rate_limit(
            client_ip="127.0.0.1",
            endpoint="/chat",
        )
