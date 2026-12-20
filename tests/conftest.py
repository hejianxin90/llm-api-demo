import pytest_asyncio

from app.sessions.manager import session_manager
from app.core.redis_client import redis_client


@pytest_asyncio.fixture
async def test_session():
    """创建独立 Redis 测试会话，并在测试结束后清理。"""
    session_id = await session_manager.create_session()

    yield session_id

    await redis_client.delete(f"session:{session_id}")
    await redis_client.delete(f"session_lock:{session_id}")