from unittest.mock import AsyncMock, patch

import httpx
import pytest

from api import app
from app.services.llm_service import llm_service
from app.sessions.manager import session_manager
from app.services.concurrency import ConcurrencyLimitTimeout
from api import enforce_rate_limit
from app.middleware.rate_limit import (
    RateLimitExceeded,
    RateLimitBackendUnavailable,
)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_chat_rollback(test_session):
    session_id = test_session

    old_message = "这是一条原有历史消息"
    failed_message = "这是一条模拟失败的请求"

    # 写入原有历史消息
    await session_manager.add_message(
        session_id,
        "user",
        old_message,
    )

    # 模拟模型调用失败
    with patch.object(
        llm_service,
        "chat_async_with_cost",
        new_callable=AsyncMock,
    ) as mock_chat:

        mock_chat.side_effect = RuntimeError("模拟模型调用失败")

        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:

            response = await client.post(
                "/chat",
                json={
                    "session_id": session_id,
                    "message": failed_message,
                },
            )

    # 验证模型调用发生
    assert mock_chat.called

    # 验证接口返回 502
    assert response.status_code == 502

    # 检查 Redis 会话历史
    messages = await session_manager.get_messages(session_id)

    # 失败请求应该被删除
    assert not any(
        message["role"] == "user" and message["content"] == failed_message
        for message in messages
    )

    # 原有历史消息应该保留
    assert any(
        message["role"] == "user" and message["content"] == old_message
        for message in messages
    )

    # 不应该保存失败的 assistant 回复
    assert not any(message["role"] == "assistant" for message in messages)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_chat_concurrency_timeout_rollback(test_session):
    session_id = test_session
    failed_message = "模拟并发许可等待超时"

    with patch.object(
        llm_service,
        "chat_async_with_cost",
        new_callable=AsyncMock,
    ) as mock_chat:

        mock_chat.side_effect = ConcurrencyLimitTimeout("LLM 并发请求已满")

        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:

            response = await client.post(
                "/chat",
                json={
                    "session_id": session_id,
                    "message": failed_message,
                },
            )

    assert mock_chat.called

    # 并发等待超时应该返回 503，而不是 502
    assert response.status_code == 503
    assert response.json()["detail"] == "模型服务当前繁忙，请稍后重试"

    messages = await session_manager.get_messages(session_id)

    # 超时请求的用户消息应该回滚
    assert not any(
        message["role"] == "user" and message["content"] == failed_message
        for message in messages
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_chat_stream_concurrency_timeout_rollback(test_session):
    session_id = test_session
    failed_message = "模拟流式并发许可等待超时"

    with patch.object(
        llm_service,
        "chat_stream",
    ) as mock_stream:

        async def raise_concurrency_timeout(*args, **kwargs):
            raise ConcurrencyLimitTimeout("LLM 并发请求已满")
            yield  # 保持这是一个异步生成器

        mock_stream.side_effect = raise_concurrency_timeout

        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:

            response = await client.post(
                "/chat/stream",
                json={
                    "session_id": session_id,
                    "message": failed_message,
                },
            )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    # 验证 SSE 错误事件
    assert "event: error" in response.text
    assert "模型服务当前繁忙，请稍后重试" in response.text

    messages = await session_manager.get_messages(session_id)

    # 超时请求的用户消息应该回滚
    assert not any(
        message["role"] == "user" and message["content"] == failed_message
        for message in messages
    )


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint",
    ["/chat", "/chat/stream"],
)
async def test_chat_rate_limit_returns_429(test_session, endpoint):
    """两个聊天接口超限时都应该返回真正的 HTTP 429。"""

    session_id = test_session
    failed_message = "模拟 IP 限流拒绝"

    with patch(
        "api.enforce_rate_limit",
        new_callable=AsyncMock,
        side_effect=RateLimitExceeded(37),
    ):
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            response = await client.post(
                endpoint,
                json={
                    "session_id": session_id,
                    "message": failed_message,
                },
            )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "37"
    assert response.json()["detail"] == "请求过于频繁，请稍后重试"

    # 限流发生在业务处理之前，不应该写入用户消息
    messages = await session_manager.get_messages(session_id)

    assert not any(
        message["role"] == "user" and message["content"] == failed_message
        for message in messages
    )


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint",
    ["/chat", "/chat/stream"],
)
async def test_chat_rate_limit_backend_error_returns_503(
    test_session,
    endpoint,
):
    """Redis 限流后端异常时，两个接口都应该返回 HTTP 503。"""

    session_id = test_session
    failed_message = "模拟 Redis 限流服务异常"

    with patch(
        "api.enforce_rate_limit",
        new_callable=AsyncMock,
        side_effect=RateLimitBackendUnavailable(),
    ):
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            response = await client.post(
                endpoint,
                json={
                    "session_id": session_id,
                    "message": failed_message,
                },
            )

    assert response.status_code == 503
    assert response.json()["detail"] == "限流服务暂时不可用，请稍后重试"

    # Redis 故障时也不能进入聊天业务流程
    messages = await session_manager.get_messages(session_id)

    assert not any(
        message["role"] == "user" and message["content"] == failed_message
        for message in messages
    )
