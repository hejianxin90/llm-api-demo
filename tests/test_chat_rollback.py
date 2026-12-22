from unittest.mock import AsyncMock, patch

import httpx
import pytest

from api import app
from app.services.llm_service import llm_service
from app.sessions.manager import session_manager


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
        message["role"] == "user"
        and message["content"] == failed_message
        for message in messages
    )

    # 原有历史消息应该保留
    assert any(
        message["role"] == "user"
        and message["content"] == old_message
        for message in messages
    )

    # 不应该保存失败的 assistant 回复
    assert not any(
        message["role"] == "assistant"
        for message in messages
    )