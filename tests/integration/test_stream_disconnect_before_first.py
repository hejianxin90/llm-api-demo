
import asyncio

import httpx
import pytest

from app.core.redis_client import redis_client
from app.sessions.manager import session_manager


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_disconnect_before_first(test_session):
    session_id = test_session

    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream(
            "POST",
            "http://127.0.0.1:8000/chat/stream",
            json={
                "message": "请详细介绍 Kubernetes 的控制平面。",
                "session_id": session_id,
            },
        ) as response:
            assert response.status_code == 200

            # 不读取任何 SSE 数据，直接关闭连接

    # 等待服务端完成取消和锁清理
    lock_key = f"session_lock:{session_id}"
    lock_exists = 1

    for _ in range(50):
        lock_exists = await redis_client.exists(lock_key)

        if lock_exists == 0:
            break

        await asyncio.sleep(0.1)

    assert lock_exists == 0, "客户端断开后 Redis 锁没有释放"

    # 检查会话历史
    messages = await session_manager.get_messages(session_id)
    roles = [message["role"] for message in messages]

    assert "assistant" not in roles
