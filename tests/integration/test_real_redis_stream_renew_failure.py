
import asyncio

import httpx
import pytest

import api
from app.core.redis_client import redis_client
from app.sessions.manager import session_manager


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_redis_stream_renew_failure(test_session):
    session_id = test_session

    async def fail_renew_lock(lock):
        await asyncio.sleep(0)
        raise RuntimeError("模拟真实 Redis 锁续期失败")

    original_renew = session_manager._renew_lock

    try:
        session_manager._renew_lock = fail_renew_lock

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

        # 检查 SSE 事件
        has_error = "event: error" in body
        has_done = "event: done" in body

        assert response.status_code == 200
        assert has_error
        assert not has_done

        # 检查会话历史
        messages = await session_manager.get_messages(session_id)
        roles = [message["role"] for message in messages]

        assert "user" not in roles
        assert "assistant" not in roles

        # 检查真实 Redis 锁是否释放
        lock_key = f"session_lock:{session_id}"
        lock_exists = await redis_client.exists(lock_key)

        assert lock_exists == 0

    finally:
        session_manager._renew_lock = original_renew
