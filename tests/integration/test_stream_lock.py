
import asyncio

import httpx
import pytest

from app.core.redis_client import redis_client
from app.sessions.manager import session_manager


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_lock_blocks_concurrent_request(test_session):
    session_id = test_session

    first_request_started = asyncio.Event()
    first_request_finished = asyncio.Event()
    second_request_result = {}

    transport = httpx.ASGITransport(app=__import__("api").app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        timeout=30,
    ) as client:

        async def request_a():
            async with session_manager.session_lock(session_id):
                first_request_started.set()

                # 模拟第一个流式请求持有会话锁
                await asyncio.sleep(12)

            first_request_finished.set()

        async def request_b():
            await first_request_started.wait()

            response = await client.post(
                "/chat/stream",
                json={
                    "session_id": session_id,
                    "message": "请介绍 Redis 的数据结构。",
                },
            )

            second_request_result["status_code"] = response.status_code
            second_request_result["body"] = response.text

        await asyncio.gather(
            request_a(),
            request_b(),
        )

    assert first_request_finished.is_set()

    assert second_request_result["status_code"] == 200
    assert "event: error" in second_request_result["body"]
    assert "会话正在处理中，请稍后重试" in second_request_result["body"]

    # 确认请求 A 结束后锁已经释放
    lock_key = f"session_lock:{session_id}"
    lock_exists = await redis_client.exists(lock_key)

    assert lock_exists == 0
