import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from app.core.config import settings
from app.core.metrics import (
    LLM_GLOBAL_CONCURRENCY_BACKEND_ERRORS,
    LLM_GLOBAL_CONCURRENCY_IN_PROGRESS,
    LLM_GLOBAL_CONCURRENCY_LEASE_LOSSES,
    LLM_GLOBAL_CONCURRENCY_WAIT_TIMEOUTS,
)
from app.core.redis_client import redis_client


class GlobalConcurrencyWaitTimeout(Exception):
    """等待 Redis 全局并发许可超时。"""


class GlobalConcurrencyBackendUnavailable(Exception):
    """Redis 全局并发控制后端不可用。"""


class GlobalConcurrencyLeaseLost(Exception):
    """请求持有的 Redis 全局并发租约丢失。"""


# 使用 Redis 服务器时间，避免不同 Worker 的系统时钟偏差。
ACQUIRE_SCRIPT = """
local key = KEYS[1]
local member = ARGV[1]
local max_concurrency = tonumber(ARGV[2])
local ttl_ms = tonumber(ARGV[3])

local t = redis.call('TIME')
local now_ms = t[1] * 1000 + math.floor(t[2] / 1000)

-- 清理已经过期的许可
redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms)

-- 检查全局并发额度
local current = redis.call('ZCARD', key)
if current >= max_concurrency then
    return 0
end

-- 申请新的租约
redis.call('ZADD', key, now_ms + ttl_ms, member)
return 1
"""


RENEW_SCRIPT = """
local key = KEYS[1]
local member = ARGV[1]
local ttl_ms = tonumber(ARGV[2])

local t = redis.call('TIME')
local now_ms = t[1] * 1000 + math.floor(t[2] / 1000)

local score = redis.call('ZSCORE', key, member)

-- 不存在或已经过期，不能重新取得许可
if not score or tonumber(score) <= now_ms then
    redis.call('ZREM', key, member)
    return 0
end

-- 只更新已经存在且仍然有效的租约
redis.call('ZADD', key, 'XX', now_ms + ttl_ms, member)
return 1
"""


RELEASE_SCRIPT = """
local key = KEYS[1]
local member = ARGV[1]

return redis.call('ZREM', key, member)
"""


class RedisGlobalConcurrencyLimiter:
    """基于 Redis ZSET 租约的跨 Worker 全局并发限制器。"""

    def __init__(
        self,
        redis_operation_timeout: float,
        max_concurrency: int,
        wait_timeout: float,
        lease_ttl: int,
        renew_interval: float,
        poll_interval: float,
        redis_key: str = "llm:global:concurrency",
    ):
        if max_concurrency < 1:
            raise ValueError("max_concurrency 必须大于或等于 1")
        if wait_timeout <= 0:
            raise ValueError("wait_timeout 必须大于 0")
        if lease_ttl <= 0:
            raise ValueError("lease_ttl 必须大于 0")
        if renew_interval <= 0:
            raise ValueError("renew_interval 必须大于 0")
        if renew_interval >= lease_ttl:
            raise ValueError("renew_interval 必须小于 lease_ttl")
        if poll_interval <= 0:
            raise ValueError("poll_interval 必须大于 0")
        if redis_operation_timeout <= 0:
            raise ValueError("redis_operation_timeout 必须大于 0")

        self.redis_operation_timeout = redis_operation_timeout
        self.max_concurrency = max_concurrency
        self.wait_timeout = wait_timeout
        self.lease_ttl = lease_ttl
        self.renew_interval = renew_interval
        self.poll_interval = poll_interval
        self.redis_key = redis_key

    @property
    def lease_ttl_ms(self) -> int:
        return self.lease_ttl * 1000

    async def _eval(self, script: str, *args):
        """执行 Redis Lua 脚本；后端异常一律 fail closed。"""
        try:
            async with asyncio.timeout(self.redis_operation_timeout):
                return await redis_client.eval(
                    script,
                    1,
                    self.redis_key,
                    *args,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LLM_GLOBAL_CONCURRENCY_BACKEND_ERRORS.inc()
            raise GlobalConcurrencyBackendUnavailable(
                "Redis 全局并发控制暂时不可用"
            ) from exc

    async def _try_acquire(self, member: str) -> bool:
        result = await self._eval(
            ACQUIRE_SCRIPT,
            member,
            self.max_concurrency,
            self.lease_ttl_ms,
        )
        return bool(result)

    async def _renew(self, member: str) -> bool:
        result = await self._eval(
            RENEW_SCRIPT,
            member,
            self.lease_ttl_ms,
        )
        return bool(result)

    async def _release(self, member: str) -> None:
        await self._eval(RELEASE_SCRIPT, member)

    async def _wait_for_lease(self, member: str) -> None:
        """在等待期限内轮询申请全局许可。"""
        deadline = asyncio.get_running_loop().time() + self.wait_timeout

        while True:
            if await self._try_acquire(member):
                return

            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                LLM_GLOBAL_CONCURRENCY_WAIT_TIMEOUTS.inc()
                raise GlobalConcurrencyWaitTimeout(
                    "等待 Redis 全局并发许可超时，请稍后重试"
                )

            await asyncio.sleep(min(self.poll_interval, remaining))

    async def _renew_loop(
        self,
        member: str,
        owner_task: asyncio.Task,
        lease_lost: asyncio.Event,
        backend_failed: asyncio.Event,
    ) -> None:
        """定期续租；任何无法确认租约有效的情况都终止业务任务。"""
        try:
            while True:
                await asyncio.sleep(self.renew_interval)

                try:
                    renewed = await self._renew(member)

                    if not renewed:
                        lease_lost.set()
                        LLM_GLOBAL_CONCURRENCY_LEASE_LOSSES.inc()
                        owner_task.cancel()
                        return

                except asyncio.CancelledError:
                    raise

                except Exception:
                    # 无法确认租约状态，必须 fail closed。
                    backend_failed.set()
                    owner_task.cancel()
                    return

        except asyncio.CancelledError:
            raise

    @asynccontextmanager
    async def acquire(self):
        member = str(uuid.uuid4())
        acquired = False
        renew_task = None
        owner_task = asyncio.current_task()
        lease_lost = asyncio.Event()
        backend_failed = asyncio.Event()

        if owner_task is None:
            raise RuntimeError("全局并发许可必须在 asyncio Task 中申请")

        tracer = trace.get_tracer(__name__)

        try:
            with tracer.start_as_current_span("llm.concurrency.acquire") as span:
                span.set_attribute(
                    "llm.concurrency.max",
                    self.max_concurrency,
                )
                span.set_attribute(
                    "llm.concurrency.wait_timeout",
                    self.wait_timeout,
                )
                span.set_attribute(
                    "llm.concurrency.lease_ttl",
                    self.lease_ttl,
                )

                start_time = time.perf_counter()

                try:
                    await self._wait_for_lease(member)
                    acquired = True

                    wait_duration = (time.perf_counter() - start_time) * 1000

                    span.set_attribute(
                        "llm.concurrency.acquired",
                        True,
                    )
                    span.set_attribute(
                        "llm.concurrency.wait_duration_ms",
                        wait_duration,
                    )

                except Exception as exc:
                    wait_duration = (time.perf_counter() - start_time) * 1000

                    span.set_attribute(
                        "llm.concurrency.acquired",
                        False,
                    )
                    span.set_attribute(
                        "llm.concurrency.wait_duration_ms",
                        wait_duration,
                    )
                    span.set_attribute(
                        "error.type",
                        type(exc).__name__,
                    )
                    span.set_status(
                        Status(
                            StatusCode.ERROR,
                            type(exc).__name__,
                        )
                    )
                    raise

            LLM_GLOBAL_CONCURRENCY_IN_PROGRESS.inc()

            renew_task = asyncio.create_task(
                self._renew_loop(
                    member,
                    owner_task,
                    lease_lost,
                    backend_failed,
                )
            )

            try:
                yield
            except asyncio.CancelledError:
                # 区分租约故障导致的取消与调用方主动取消。
                if backend_failed.is_set():
                    raise GlobalConcurrencyBackendUnavailable(
                        "Redis 续租失败，全局并发许可无法确认"
                    )
                if lease_lost.is_set():
                    raise GlobalConcurrencyLeaseLost("Redis 全局并发租约已经丢失")
                raise

        finally:
            if renew_task is not None:
                renew_task.cancel()
                try:
                    await renew_task
                except asyncio.CancelledError:
                    pass

            if acquired:
                LLM_GLOBAL_CONCURRENCY_IN_PROGRESS.dec()
                await self._release_safely(member)

    async def _release_safely(self, member: str) -> None:
        """通过独立任务释放租约，抵御调用方的重复取消。"""
        release_task = asyncio.create_task(self._release(member))
        cancelled = False

        while not release_task.done():
            try:
                await asyncio.shield(release_task)
            except asyncio.CancelledError:
                # 记录取消，但继续等待释放任务。
                cancelled = True
            except GlobalConcurrencyBackendUnavailable:
                # Redis 不可用时，依靠租约 TTL 自动回收。
                break

        # 读取任务结果，确保异常不会成为未处理的后台任务异常。
        if release_task.done() and not release_task.cancelled():
            try:
                release_task.result()
            except GlobalConcurrencyBackendUnavailable:
                pass

        # 租约释放完成后，再传播调用方的取消。
        if cancelled:
            raise asyncio.CancelledError


global_concurrency_limiter = RedisGlobalConcurrencyLimiter(
    max_concurrency=settings.llm_global_max_concurrency,
    wait_timeout=settings.llm_concurrency_wait_timeout,
    lease_ttl=settings.llm_global_lease_ttl,
    renew_interval=settings.llm_global_lease_renew_interval,
    poll_interval=settings.llm_global_poll_interval,
    redis_operation_timeout=settings.llm_global_redis_operation_timeout,
)
