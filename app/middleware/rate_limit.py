
import logging

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.metrics import (
    RATE_LIMIT_REJECTIONS,
    RATE_LIMIT_BACKEND_ERRORS,
)
from app.core.redis_client import redis_client


logger = logging.getLogger(__name__)


# 固定窗口限流：计数和设置过期时间在同一个 Lua 脚本中原子执行。
RATE_LIMIT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])

if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end

local ttl = redis.call('TTL', KEYS[1])

return {current, ttl}
"""


class RateLimitExceeded(Exception):
    """请求超过限流额度。"""

    def __init__(self, retry_after: int):
        self.retry_after = max(1, retry_after)
        super().__init__("请求过于频繁")


class RateLimitBackendUnavailable(Exception):
    """Redis 限流后端不可用。"""


class RateLimitConfigurationError(Exception):
    """限流配置或客户端信息不合法。"""


async def enforce_rate_limit(client_ip: str | None, endpoint: str) -> None:
    """
    根据客户端 IP 执行 Redis 固定窗口限流。

    相同 IP 的不同 Session 共用额度。
    """

    if not settings.rate_limit_enabled:
        return

    if not client_ip:
        raise RateLimitConfigurationError("无法获取客户端 IP")

    if settings.rate_limit_requests < 1 or settings.rate_limit_window < 1:
        raise RateLimitConfigurationError("限流配置必须大于 0")

    key = f"rate_limit:chat:{client_ip}"

    try:
        result = await redis_client.eval(
            RATE_LIMIT_SCRIPT,
            1,
            key,
            settings.rate_limit_window,
        )
    except RedisError as exc:
        RATE_LIMIT_BACKEND_ERRORS.labels(endpoint=endpoint).inc()
        logger.exception("Redis 限流检查失败，endpoint=%s", endpoint)
        raise RateLimitBackendUnavailable from exc

    current = int(result[0])
    ttl = int(result[1])

    if current > settings.rate_limit_requests:
        RATE_LIMIT_REJECTIONS.labels(endpoint=endpoint).inc()
        raise RateLimitExceeded(ttl)
