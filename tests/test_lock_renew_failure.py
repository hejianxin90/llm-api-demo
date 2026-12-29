import asyncio
from unittest.mock import AsyncMock
from app.sessions.manager import session_manager
from unittest.mock import patch

import pytest

import app.sessions.manager as manager_module
from app.sessions.manager import SessionManager, LockRenewalError


class FakeLock:
    def __init__(self):
        self.extend_called = False
        self.owned_called = False
        self.release_called = False

    async def acquire(self):
        return True

    async def extend(self, seconds, replace_ttl=False):
        self.extend_called = True
        raise RuntimeError("模拟 Redis 锁续期失败")

    async def owned(self):
        self.owned_called = True
        return True

    async def release(self):
        self.release_called = True
        return True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_lock_renew_failure_stops_business_task():
    fake_lock = FakeLock()
    manager = SessionManager()

    business_stopped = False
    business_error = None

    with patch.object(
        manager_module.redis_client,
        "lock",
        return_value=fake_lock,
    ):

        async def fake_renew_lock(lock):
            await lock.extend(60, replace_ttl=True)

        manager._renew_lock = fake_renew_lock

        async def business_task():
            nonlocal business_stopped, business_error

            try:
                async with manager.session_lock("test-renew-failure"):
                    while True:
                        await asyncio.sleep(0.1)

            except LockRenewalError as exc:
                business_stopped = True
                business_error = str(exc)

        import asyncio

        await business_task()

    assert fake_lock.extend_called
    assert business_stopped
    assert business_error
    assert fake_lock.owned_called
    assert fake_lock.release_called


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_lock_success():
    """锁续期成功后，继续等待下一次续期。"""

    lock = AsyncMock()
    sleep_calls = 0

    async def fake_sleep(seconds):
        nonlocal sleep_calls
        sleep_calls += 1

        if sleep_calls == 2:
            raise asyncio.CancelledError

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "app.sessions.manager.asyncio.sleep",
            fake_sleep,
        )

        with pytest.raises(asyncio.CancelledError):
            await session_manager._renew_lock(lock)

    assert lock.extend.await_count == 1
    lock.extend.assert_awaited_once_with(
        60,
        replace_ttl=True,
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_lock_cancelled():
    """Redis 锁续期时收到取消异常，应正常传播。"""

    lock = AsyncMock()
    lock.extend.side_effect = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await session_manager._renew_lock(lock)

    lock.extend.assert_awaited_once_with(
        60,
        replace_ttl=True,
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_lock_extend_failure():
    """Redis extend 失败时，应记录异常并重新抛出。"""

    lock = AsyncMock()
    lock.extend.side_effect = RuntimeError("模拟 Redis 续期失败")

    async def fake_sleep(seconds):
        return None

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "app.sessions.manager.asyncio.sleep",
            fake_sleep,
        )

        with pytest.raises(
            RuntimeError,
            match="模拟 Redis 续期失败",
        ):
            await session_manager._renew_lock(lock)

    lock.extend.assert_awaited_once_with(
        60,
        replace_ttl=True,
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_session_lock_does_not_release_unowned_lock():
    """锁不属于当前任务时，不应释放锁。"""

    from unittest.mock import AsyncMock, patch

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.return_value = False

    async def fake_renew_lock(lock):
        await asyncio.Event().wait()

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        async with session_manager.session_lock("test-session"):
            pass

    fake_lock.owned.assert_awaited_once()
    fake_lock.release.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_session_lock_handles_cleanup_error(caplog):
    """锁清理发生异常时，应记录日志并结束清理流程。"""

    import logging
    from unittest.mock import AsyncMock, patch

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.side_effect = RuntimeError("模拟锁所有权检查失败")

    async def fake_renew_lock(lock):
        await asyncio.Event().wait()

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        with caplog.at_level(logging.ERROR):
            async with session_manager.session_lock("test-session"):
                pass

    fake_lock.owned.assert_awaited_once()
    fake_lock.release.assert_not_awaited()

    assert "Redis 锁清理失败" in caplog.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_session_lock_propagates_external_cancellation():
    """外部取消应正常传播，不应转换成 LockRenewalError。"""

    from unittest.mock import AsyncMock, patch

    from app.sessions.manager import LockRenewalError

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.return_value = True

    async def fake_renew_lock(lock):
        await asyncio.Event().wait()

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        with pytest.raises(asyncio.CancelledError) as exc_info:
            async with session_manager.session_lock("test-session"):
                raise asyncio.CancelledError("客户端主动断开")

    assert exc_info.value.args == ("客户端主动断开",)
    fake_lock.release.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_done_callback_ignores_error_during_cleanup():
    """清理开始后，续期回调不应再次取消业务任务。"""

    from unittest.mock import AsyncMock, patch

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.return_value = True

    async def fake_renew_lock(lock):
        await asyncio.Event().wait()

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        async with session_manager.session_lock("test-session"):
            pass

    fake_lock.release.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_done_callback_ignores_error_after_cleanup_started():
    """清理开始后，续期任务异常不应再次取消业务任务。"""

    from unittest.mock import AsyncMock, patch

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.return_value = True

    renew_started = asyncio.Event()
    allow_renew_failure = asyncio.Event()

    async def fake_renew_lock(lock):
        renew_started.set()
        await allow_renew_failure.wait()
        raise RuntimeError("清理期间模拟续期异常")

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        async with session_manager.session_lock("test-session"):
            await renew_started.wait()

            # 主动进入 finally 清理阶段之前，
            # 让续期任务准备抛出异常。
            allow_renew_failure.set()

            # 给续期任务一个事件循环调度机会。
            await asyncio.sleep(0)

        # 退出上下文后，等待 done callback 执行。
        await asyncio.sleep(0)

    fake_lock.release.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_renew_done_callback_returns_when_no_exception():
    """续期任务正常结束时，done callback 不应取消业务任务。"""

    from unittest.mock import AsyncMock, patch

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.return_value = True

    renew_started = asyncio.Event()
    finish_renew = asyncio.Event()
    callback_finished = asyncio.Event()

    async def fake_renew_lock(lock):
        renew_started.set()
        await finish_renew.wait()
        return None

    original_create_task = asyncio.create_task

    def tracked_create_task(coro, **kwargs):
        task = original_create_task(coro, **kwargs)

        def mark_done(_):
            callback_finished.set()

        # 这里的 callback 在 session_lock 自己注册的 callback 后执行
        task.add_done_callback(mark_done)
        return task

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ), patch(
        "app.sessions.manager.asyncio.create_task",
        side_effect=tracked_create_task,
    ):
        async with session_manager.session_lock("test-session"):
            await renew_started.wait()
            finish_renew.set()

            # 确认续期任务结束，且前面的业务 callback 已执行
            await asyncio.wait_for(
                callback_finished.wait(),
                timeout=2,
            )

        fake_lock.release.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_session_lock_handles_cleanup_cancelled(caplog):
    """测试锁清理阶段收到 CancelledError 时记录日志。"""

    import logging
    from unittest.mock import AsyncMock, patch

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True

    # cleanup() 执行 lock.owned() 时模拟取消
    fake_lock.owned.side_effect = asyncio.CancelledError("模拟锁清理阶段取消")

    async def fake_renew_lock(lock):
        await asyncio.Event().wait()

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        with caplog.at_level(logging.ERROR):
            async with session_manager.session_lock("test-session"):
                pass

    assert fake_lock.owned.await_count == 1

    # 取消发生在 cleanup() 内部，外层捕获并记录日志
    assert "Redis 锁清理被取消" in caplog.text

    # owned() 被取消，因此不会继续释放锁
    fake_lock.release.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_session_lock_acquire_error_is_propagated():
    """Redis 获取锁失败时，记录错误 Span 后重新抛出原异常。"""
    fake_lock = AsyncMock()
    fake_lock.acquire.side_effect = RuntimeError("模拟 Redis acquire 失败")

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ):
        with pytest.raises(
            RuntimeError,
            match="模拟 Redis acquire 失败",
        ):
            async with session_manager.session_lock("test-acquire-error"):
                pytest.fail("获取锁失败，不应进入业务逻辑")

    fake_lock.acquire.assert_awaited_once()
    fake_lock.release.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_session_lock_cleanup_cancellation_is_logged(caplog):
    """清理锁时收到 CancelledError，记录日志并完成清理流程。"""
    import logging

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.side_effect = asyncio.CancelledError("模拟清理阶段取消")

    async def fake_renew_lock(lock):
        await asyncio.Event().wait()

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        with caplog.at_level(logging.ERROR):
            async with session_manager.session_lock("test-cleanup-cancel"):
                pass

    fake_lock.owned.assert_awaited_once()
    fake_lock.release.assert_not_awaited()
    assert "Redis 锁清理被取消" in caplog.text

@pytest.mark.unit
@pytest.mark.asyncio
async def test_session_lock_release_error_is_logged_and_suppressed(caplog):
    """Redis 释放会话锁失败时，记录错误日志并完成清理。"""
    import logging

    fake_lock = AsyncMock()
    fake_lock.acquire.return_value = True
    fake_lock.owned.return_value = True
    fake_lock.release.side_effect = RuntimeError(
        "模拟 Redis release 失败"
    )

    async def fake_renew_lock(lock):
        await asyncio.Event().wait()

    with patch(
        "app.sessions.manager.redis_client.lock",
        return_value=fake_lock,
    ), patch.object(
        session_manager,
        "_renew_lock",
        side_effect=fake_renew_lock,
    ):
        with caplog.at_level(logging.ERROR):
            async with session_manager.session_lock(
                "test-release-error"
            ):
                pass

    fake_lock.owned.assert_awaited_once()
    fake_lock.release.assert_awaited_once()

    assert "Redis 锁清理失败" in caplog.text
    assert "模拟 Redis release 失败" in caplog.text