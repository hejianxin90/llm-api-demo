
import asyncio

import httpx
import pytest

import api
from app.core.redis_client import redis_client
from app.sessions.manager import session_manager


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_partial_renew_failure(test_session):
    session_id = test_session

    # 控制续期失败的触发时机
    renew_trigger = asyncio.Event()

    async def fail_renew_lock(lock):
        await renew_trigger.wait()
        raise RuntimeError("模拟流式输出期间 Redis 锁续期失败")

    # 模拟模型先输出一段内容，再等待取消
    async def fake_chat_stream(messages, on_cost=None):
        yield "这是已经发送的部分内容"

        # 确保第一段内容已经交给 SSE 发送流程
        await asyncio.sleep(0.1)

        # 触发 Redis 锁续期失败
        renew_trigger.set()

        # 等待业务任务被取消
        await asyncio.Event().wait()

    original_renew = session_manager._renew_lock
    original_chat_stream = api.llm_service.chat_stream

    try:
        session_manager._renew_lock = fail_renew_lock
        api.llm_service.chat_stream = fake_chat_stream

        transport = httpx.ASGITransport(app=api.app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            timeout=30,
        ) as client:
            response = await client.post(
                "/chat/stream",
                json={
                    "session_id": session_id,
                    "message": "请介绍 Kubernetes",
                },
            )

        body = response.text

        # 验证 SSE
        has_partial = "这是已经发送的部分内容" in body
        has_error = "event: error" in body
        has_done = "event: done" in body

        assert response.status_code == 200
        assert has_partial
        assert has_error
        assert not has_done

        # 检查 Redis 会话历史
        messages = await session_manager.get_messages(session_id)
        roles = [message["role"] for message in messages]

        assert "user" in roles
        assert "assistant" not in roles

        # 检查真实 Redis 锁是否释放
        lock_key = f"session_lock:{session_id}"
        lock_exists = await redis_client.exists(lock_key)

        assert lock_exists == 0

    finally:
        session_manager._renew_lock = original_renew
        api.llm_service.chat_stream = original_chat_stream
