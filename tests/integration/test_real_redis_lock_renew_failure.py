
import asyncio

import httpx
import pytest

import api
from app.core.redis_client import redis_client


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_redis_lock_renew_failure(test_session):
    session_id = test_session

    # 只模拟续期失败，Redis 本身保持正常
    async def fail_renew_lock(lock):
        await asyncio.sleep(0)
        raise RuntimeError("模拟真实 Redis 锁续期失败")

    original_renew = api.session_manager._renew_lock

    try:
        api.session_manager._renew_lock = fail_renew_lock

        transport = httpx.ASGITransport(app=api.app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/chat",
                json={
                    "session_id": session_id,
                    "message": "请简单介绍一下 Kubernetes",
                },
            )

        # 验证 API 返回状态码
        assert response.status_code == 503

        # 验证真实 Redis 锁已经释放
        lock_key = f"session_lock:{session_id}"
        lock_exists = await redis_client.exists(lock_key)

        assert lock_exists == 0

    finally:
        api.session_manager._renew_lock = original_renew
