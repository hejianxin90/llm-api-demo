import asyncio
import uuid
from unittest.mock import  patch
import pytest

from app.core.redis_client import redis_client
from app.services.global_concurrency import (
    GlobalConcurrencyLeaseLost,
    GlobalConcurrencyWaitTimeout,
    RedisGlobalConcurrencyLimiter,
    GlobalConcurrencyBackendUnavailable,
)


def make_limiter(
    *,
    key=None,
    max_concurrency=1,
    wait_timeout=0.2,
    lease_ttl=3,
    renew_interval=0.5,
    poll_interval=0.01,
    redis_operation_timeout=2.0,
):
    return RedisGlobalConcurrencyLimiter(
        max_concurrency=max_concurrency,
        wait_timeout=wait_timeout,
        lease_ttl=lease_ttl,
        renew_interval=renew_interval,
        poll_interval=poll_interval,
        redis_operation_timeout=redis_operation_timeout,
        redis_key=key or f"test:llm:global:{uuid.uuid4()}",
    )


@pytest.mark.asyncio
async def test_two_limiter_instances_share_global_limit():
    """两个独立 limiter 实例必须共享 Redis 全局并发额度。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter_a = make_limiter(key=key, max_concurrency=1)
    limiter_b = make_limiter(key=key, max_concurrency=1)

    entered = asyncio.Event()
    release = asyncio.Event()

    async def first_worker():
        async with limiter_a.acquire():
            entered.set()
            await release.wait()

    task = asyncio.create_task(first_worker())

    try:
        await asyncio.wait_for(entered.wait(), timeout=1)

        with pytest.raises(GlobalConcurrencyWaitTimeout):
            async with limiter_b.acquire():
                pass
    finally:
        release.set()
        await task
        await redis_client.delete(key)


@pytest.mark.asyncio
async def test_permit_released_after_normal_exit():
    """正常退出后，Redis 中的许可必须释放。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(key=key)

    try:
        async with limiter.acquire():
            assert await redis_client.zcard(key) == 1

        assert await redis_client.zcard(key) == 0

        # 释放后可以再次申请
        async with limiter.acquire():
            assert await redis_client.zcard(key) == 1
    finally:
        await redis_client.delete(key)


@pytest.mark.asyncio
async def test_permit_released_after_exception():
    """业务异常发生后，许可必须释放。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(key=key)

    try:
        with pytest.raises(ValueError):
            async with limiter.acquire():
                raise ValueError("模拟模型请求异常")

        assert await redis_client.zcard(key) == 0

        async with limiter.acquire():
            assert await redis_client.zcard(key) == 1
    finally:
        await redis_client.delete(key)


@pytest.mark.asyncio
async def test_permit_released_after_cancellation():
    """调用任务取消后，许可必须释放。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(key=key)

    entered = asyncio.Event()

    async def worker():
        async with limiter.acquire():
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(worker())

    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert await redis_client.zcard(key) == 0

        async with limiter.acquire():
            assert await redis_client.zcard(key) == 1
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await redis_client.delete(key)


@pytest.mark.asyncio
async def test_lease_is_renewed_for_long_running_request():
    """请求持续时间超过 TTL 时，后台续租应保持许可有效。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(
        key=key,
        lease_ttl=1,
        renew_interval=0.2,
        wait_timeout=1,
    )

    try:
        async with limiter.acquire():
            # 超过一个租约 TTL，续租任务应已执行多次
            await asyncio.sleep(1.3)

            assert await redis_client.zcard(key) == 1

            # 另一个 limiter 仍然不能获取许可
            another = make_limiter(
                key=key,
                max_concurrency=1,
                wait_timeout=0.05,
                lease_ttl=1,
                renew_interval=0.2,
            )

            with pytest.raises(GlobalConcurrencyWaitTimeout):
                async with another.acquire():
                    pass
    finally:
        await redis_client.delete(key)


@pytest.mark.asyncio
async def test_lost_lease_cancels_owner_task():
    """租约被外部删除后，续租必须发现丢失并终止持有许可的任务。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(
        key=key,
        lease_ttl=3,
        renew_interval=0.1,
        wait_timeout=1,
    )

    entered = asyncio.Event()

    async def worker():
        async with limiter.acquire():
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(worker())

    try:
        await asyncio.wait_for(entered.wait(), timeout=1)

        members = await redis_client.zrange(key, 0, -1)
        assert len(members) == 1

        # 模拟其他操作导致当前请求租约丢失
        await redis_client.zrem(key, members[0])

        with pytest.raises(GlobalConcurrencyLeaseLost):
            await asyncio.wait_for(task, timeout=1)

        assert await redis_client.zcard(key) == 0
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await redis_client.delete(key)


@pytest.mark.asyncio
async def test_expired_lease_is_reclaimed():
    """已经过期的许可应被下一次申请自动清理。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(
        key=key,
        lease_ttl=1,
        renew_interval=0.2,
    )

    try:
        # 模拟一个没有续租的旧 Worker 留下的租约
        await redis_client.zadd(
            key,
            {"dead-worker-request": 0},
        )

        async with limiter.acquire():
            members = await redis_client.zrange(key, 0, -1)
            assert len(members) == 1
            assert members[0] != "dead-worker-request"
    finally:
        await redis_client.delete(key)


from app.services.global_concurrency import (
    GlobalConcurrencyBackendUnavailable,
)


@pytest.mark.asyncio
async def test_redis_backend_error_fails_closed(monkeypatch):
    """申请许可时 Redis 不可用，必须拒绝请求，不能绕过限流。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(key=key)

    async def fake_eval(*args, **kwargs):
        raise ConnectionError("模拟 Redis 连接失败")

    monkeypatch.setattr(redis_client, "eval", fake_eval)

    with pytest.raises(GlobalConcurrencyBackendUnavailable):
        async with limiter.acquire():
            pytest.fail("Redis 不可用时不应该进入业务代码")


@pytest.mark.asyncio
async def test_redis_renew_error_cancels_owner_task(monkeypatch):
    """持有许可期间 Redis 续租失败，必须终止业务任务。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(
        key=key,
        lease_ttl=3,
        renew_interval=0.1,
        wait_timeout=1,
    )

    entered = asyncio.Event()
    original_eval = redis_client.eval
    renew_calls = 0

    async def fake_eval(script, *args, **kwargs):
        nonlocal renew_calls

        # 只让续租脚本失败；申请和释放仍使用真实 Redis。
        if "ZSCORE" in script:
            renew_calls += 1
            raise ConnectionError("模拟续租时 Redis 连接失败")

        return await original_eval(script, *args, **kwargs)

    monkeypatch.setattr(redis_client, "eval", fake_eval)

    async def worker():
        async with limiter.acquire():
            entered.set()
            await asyncio.Event().wait()

    try:
        task = asyncio.create_task(worker())
        await asyncio.wait_for(entered.wait(), timeout=1)

        with pytest.raises(GlobalConcurrencyBackendUnavailable):
            await asyncio.wait_for(task, timeout=1)

        assert renew_calls >= 1
    finally:
        await redis_client.delete(key)


@pytest.mark.asyncio
async def test_redis_operation_timeout_fails_closed(monkeypatch):
    """Redis 操作卡住时，必须在操作超时后 fail closed。"""
    key = f"test:llm:global:{uuid.uuid4()}"

    limiter = RedisGlobalConcurrencyLimiter(
        max_concurrency=1,
        wait_timeout=5,
        lease_ttl=10,
        renew_interval=2,
        poll_interval=0.1,
        redis_operation_timeout=0.1,
        redis_key=key,
    )

    async def fake_eval(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(redis_client, "eval", fake_eval)

    start = asyncio.get_running_loop().time()

    with pytest.raises(GlobalConcurrencyBackendUnavailable):
        async with limiter.acquire():
            pytest.fail("Redis 操作超时后不应该进入业务代码")

    elapsed = asyncio.get_running_loop().time() - start
    assert elapsed < 1


@pytest.mark.asyncio
async def test_release_safely_survives_repeated_cancellation():
    """释放任务启动后，即使外层任务再次取消，也应等待释放完成。"""
    key = f"test:llm:global:{uuid.uuid4()}"
    limiter = make_limiter(key=key)

    release_started = asyncio.Event()
    allow_release = asyncio.Event()
    release_finished = asyncio.Event()

    async def fake_release(member):
        release_started.set()
        await allow_release.wait()
        release_finished.set()

    limiter._release = fake_release

    async def worker():
        await limiter._release_safely("test-member")

    task = asyncio.create_task(worker())

    try:
        await asyncio.wait_for(release_started.wait(), timeout=1)

        task.cancel()
        await asyncio.sleep(0)

        # 再次取消外层任务
        task.cancel()
        await asyncio.sleep(0)

        allow_release.set()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)

        assert release_finished.is_set()
    finally:
        allow_release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_unexpected_renew_error_cancels_owner_task(monkeypatch):
    """续租出现非预期异常时，也必须终止业务任务。"""
    key = f"test:llm:global:{uuid.uuid4()}"

    limiter = make_limiter(
        key=key,
        lease_ttl=3,
        renew_interval=0.1,
        wait_timeout=1,
    )

    entered = asyncio.Event()

    async def fake_renew(member):
        raise RuntimeError("模拟未预期的续租异常")

    monkeypatch.setattr(limiter, "_renew", fake_renew)

    async def worker():
        async with limiter.acquire():
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(worker())

    await asyncio.wait_for(entered.wait(), timeout=1)

    with pytest.raises(GlobalConcurrencyBackendUnavailable):
        await asyncio.wait_for(task, timeout=1)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"max_concurrency": 0}, "max_concurrency 必须大于或等于 1"),
        ({"wait_timeout": 0}, "wait_timeout 必须大于 0"),
        ({"lease_ttl": 0}, "lease_ttl 必须大于 0"),
        ({"renew_interval": 0}, "renew_interval 必须大于 0"),
        (
            {"lease_ttl": 1, "renew_interval": 1},
            "renew_interval 必须小于 lease_ttl",
        ),
        ({"poll_interval": 0}, "poll_interval 必须大于 0"),
        (
            {"redis_operation_timeout": 0},
            "redis_operation_timeout 必须大于 0",
        ),
    ],
)
def test_global_limiter_rejects_invalid_configuration(overrides, message):
    """全局并发限制器拒绝无效配置。"""
    config = {
        "max_concurrency": 1,
        "wait_timeout": 1,
        "lease_ttl": 3,
        "renew_interval": 0.5,
        "poll_interval": 0.1,
        "redis_operation_timeout": 1,
    }
    config.update(overrides)

    with pytest.raises(ValueError, match=message):
        RedisGlobalConcurrencyLimiter(**config)


@pytest.mark.asyncio
async def test_eval_propagates_cancellation(monkeypatch):
    """Redis 操作被取消时，直接传播取消，不包装成后端异常。"""
    limiter = make_limiter()

    async def cancelled_eval(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(redis_client, "eval", cancelled_eval)

    with pytest.raises(asyncio.CancelledError):
        await limiter._eval("return 1", "member")


@pytest.mark.asyncio
async def test_renew_loop_propagates_cancellation(monkeypatch):
    """续租操作收到取消时，续租任务应正常传播取消。"""
    limiter = make_limiter()
    owner_task = asyncio.current_task()
    lease_lost = asyncio.Event()
    backend_failed = asyncio.Event()

    async def cancelled_sleep(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", cancelled_sleep)

    with pytest.raises(asyncio.CancelledError):
        await limiter._renew_loop(
            "member",
            owner_task,
            lease_lost,
            backend_failed,
        )

    assert not lease_lost.is_set()
    assert not backend_failed.is_set()


@pytest.mark.asyncio
async def test_renew_loop_propagates_cancelled_renew(monkeypatch):
    """Redis 续租调用自身被取消时，不应误判为后端故障。"""
    limiter = make_limiter()
    owner_task = asyncio.current_task()
    lease_lost = asyncio.Event()
    backend_failed = asyncio.Event()

    async def no_sleep(_):
        return None

    async def cancelled_renew(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    monkeypatch.setattr(limiter, "_renew", cancelled_renew)

    with pytest.raises(asyncio.CancelledError):
        await limiter._renew_loop(
            "member",
            owner_task,
            lease_lost,
            backend_failed,
        )

    assert not lease_lost.is_set()
    assert not backend_failed.is_set()


@pytest.mark.asyncio
async def test_release_safely_ignores_backend_unavailable(monkeypatch):
    """释放租约时 Redis 不可用，依赖 TTL 回收，不向外抛出后端异常。"""
    limiter = make_limiter()

    async def failed_release(_):
        raise GlobalConcurrencyBackendUnavailable("Redis 不可用")

    monkeypatch.setattr(limiter, "_release", failed_release)

    await limiter._release_safely("member")


@pytest.mark.asyncio
async def test_release_safely_consumes_release_task_exception(monkeypatch):
    """释放任务已结束时，读取任务结果并处理后端异常。"""
    limiter = make_limiter()

    async def failed_release(_):
        raise GlobalConcurrencyBackendUnavailable("Redis 不可用")

    monkeypatch.setattr(limiter, "_release", failed_release)

    await limiter._release_safely("member")


@pytest.mark.asyncio
async def test_release_safely_finishes_release_before_propagating_cancel(
    monkeypatch,
):
    """清理期间收到取消，仍等待独立释放任务完成，然后传播取消。"""
    limiter = make_limiter()
    release_started = asyncio.Event()
    allow_release = asyncio.Event()

    async def delayed_release(_):
        release_started.set()
        await allow_release.wait()

    monkeypatch.setattr(limiter, "_release", delayed_release)

    async def cancel_during_release():
        release_task = asyncio.create_task(limiter._release_safely("member"))

        await release_started.wait()
        release_task.cancel()

        await asyncio.sleep(0)
        allow_release.set()

        with pytest.raises(asyncio.CancelledError):
            await release_task

    await cancel_during_release()

@pytest.mark.asyncio
async def test_acquire_raises_when_not_running_in_asyncio_task():
    """当前执行上下文没有 asyncio Task 时，拒绝申请全局并发许可。"""
    limiter = make_limiter()

    with patch(
        "app.services.global_concurrency.asyncio.current_task",
        return_value=None,
    ):
        with pytest.raises(
            RuntimeError,
            match="全局并发许可必须在 asyncio Task 中申请",
        ):
            async with limiter.acquire():
                pass