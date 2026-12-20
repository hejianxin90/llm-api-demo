
import pytest

from app.core.redis_client import redis_client


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redis_connection():
    # 验证 Redis 连接
    result = await redis_client.ping()

    # Redis PING 应返回 True
    assert result is True
