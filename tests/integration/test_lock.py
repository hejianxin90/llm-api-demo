
import asyncio

import pytest

from app.sessions.manager import session_manager


@pytest.mark.integration
@pytest.mark.asyncio
async def test_session_lock_blocks_concurrent_request(test_session):
    session_id = test_session

    request_a_acquired = asyncio.Event()
    request_b_rejected = asyncio.Event()

    async def task_a():
        async with session_manager.session_lock(session_id):
            request_a_acquired.set()

            # 保持锁，给请求 B 留出竞争时间
            await asyncio.sleep(12)

    async def task_b():
        await request_a_acquired.wait()

        try:
            async with session_manager.session_lock(session_id):
                pytest.fail("请求 B 不应该成功获取锁")
        except TimeoutError:
            request_b_rejected.set()

    await asyncio.gather(task_a(), task_b())

    assert request_a_acquired.is_set()
    assert request_b_rejected.is_set()
