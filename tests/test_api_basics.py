import pytest
from httpx import ASGITransport, AsyncClient
import asyncio
from fastapi import Request
from app.core.request_context import request_id_var
from contextlib import asynccontextmanager
from app.sessions.manager import LockRenewalError
from app.core.redis_client import redis_client
from api import app, chat_stream, RequestIDMiddleware
from starlette.requests import Request
from app.services.concurrency import ConcurrencyLimitTimeout
from app.models.chat import ChatRequest

@pytest.mark.unit
@pytest.mark.asyncio
async def test_home():
    """测试首页接口。"""
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert response.json() == {
        "message": "Welcome to my LLM API Service!",
        "status": "running",
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_health_check():
    """测试健康检查接口。"""
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "llm-api-learning",
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_version():
    """测试版本接口返回服务名称和应用版本。"""
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/version")

    assert response.status_code == 200
    assert response.json() == {
        "service": "llm-api-learning",
        "version": app.version,
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_request_id_middleware():
    """测试 Request ID 响应头和 ContextVar 清理。"""
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/")

    request_id = response.headers.get("X-Request-ID")

    assert response.status_code == 200
    assert request_id is not None
    assert len(request_id) == 36

    # 请求结束后，当前上下文中的 request_id 应恢复为默认值。
    assert request_id_var.get() == "-"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_request_id_middleware_non_http():
    """非 HTTP 类型的 ASGI 请求应直接传递给下游应用。"""

    called = False

    async def fake_app(scope, receive, send):
        nonlocal called
        called = True

    middleware = RequestIDMiddleware(fake_app)

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
    }

    async def fake_receive():
        return {"type": "websocket.connect"}

    async def fake_send(message):
        pass

    await middleware(scope, fake_receive, fake_send)

    assert called is True
    assert "state" not in scope


@pytest.mark.unit
@pytest.mark.asyncio
async def test_global_exception_handler():
    """测试全局异常处理器返回安全错误信息。"""

    @app.get("/test-global-exception")
    async def raise_test_exception():
        raise RuntimeError("这是内部敏感异常信息")

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        response = await client.get("/test-global-exception")

    assert response.status_code == 500

    data = response.json()

    assert data["code"] == 500
    assert data["message"] == "服务器内部错误"
    assert isinstance(data["request_id"], str)
    assert len(data["request_id"]) == 36
    assert "这是内部敏感异常信息" not in response.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_session_success(test_session):
    """测试成功删除会话。"""
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.delete(f"/sessions/{test_session}")

    assert response.status_code == 200
    assert response.json() == {
        "message": "会话已删除",
        "session_id": test_session,
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_session_not_found():
    """测试删除不存在的会话。"""
    session_id = "nonexistent-session-for-test"

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.delete(f"/sessions/{session_id}")

    assert response.status_code == 404
    assert response.json()["detail"] == "会话不存在"


from unittest.mock import AsyncMock

from app.services.llm_service import llm_service
from app.sessions.manager import session_manager


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_success(test_session, monkeypatch):
    """测试普通聊天接口成功调用模型并保存对话历史。"""

    mock_chat = AsyncMock(return_value=("这是模拟的 AI 回复", 0.001))

    monkeypatch.setattr(
        llm_service,
        "chat_async_with_cost",
        mock_chat,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": test_session,
                "message": "你好，请介绍一下 Kubernetes。",
            },
        )

    # 1. 验证 HTTP 响应
    assert response.status_code == 200

    data = response.json()

    assert data["session_id"] == test_session
    assert data["answer"] == "这是模拟的 AI 回复"
    assert data["model"]

    # 2. 验证模型服务确实被调用
    mock_chat.assert_awaited_once()

    messages_sent_to_llm = mock_chat.await_args.args[0]

    assert messages_sent_to_llm[-1] == {
        "role": "user",
        "content": "你好，请介绍一下 Kubernetes。",
    }

    # 3. 验证 Redis 中保存了完整对话
    messages = await session_manager.get_messages(test_session)

    assert messages[-2] == {
        "role": "user",
        "content": "你好，请介绍一下 Kubernetes。",
    }

    assert messages[-1] == {
        "role": "assistant",
        "content": "这是模拟的 AI 回复",
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_lock_timeout(test_session, monkeypatch):
    """测试普通聊天接口获取会话锁超时返回 409。"""

    @asynccontextmanager
    async def raise_timeout(session_id):
        raise TimeoutError("模拟会话锁等待超时")
        yield  # 使函数成为异步生成器

    monkeypatch.setattr(
        session_manager,
        "session_lock",
        raise_timeout,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": test_session,
                "message": "测试锁等待超时",
            },
        )

    assert response.status_code == 409
    assert response.json()["detail"] == "会话正在处理中，请稍后重试"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_lock_renewal_failure(test_session, monkeypatch):
    """测试普通聊天接口锁续期失败返回 503。"""

    @asynccontextmanager
    async def raise_lock_renewal_error(session_id):
        raise LockRenewalError("模拟会话锁续期失败")
        yield

    monkeypatch.setattr(
        session_manager,
        "session_lock",
        raise_lock_renewal_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": test_session,
                "message": "测试锁续期失败",
            },
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "会话锁续期失败，请重试"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_session_not_found(monkeypatch):
    """测试普通聊天接口的会话不存在时返回 404。"""

    async def raise_session_not_found(session_id):
        raise ValueError("会话不存在或已过期")

    monkeypatch.setattr(
        session_manager,
        "get_messages",
        raise_session_not_found,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": "nonexistent-session",
                "message": "你好",
            },
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "会话不存在或已过期，请创建新会话"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_model_error(test_session, monkeypatch):
    """测试普通聊天接口在模型调用失败时返回 502。"""

    async def raise_model_error(messages):
        raise RuntimeError("模拟 DeepSeek API 调用异常")

    monkeypatch.setattr(
        llm_service,
        "chat_async_with_cost",
        raise_model_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": test_session,
                "message": "你好",
            },
        )

    assert response.status_code == 502
    assert "模拟 DeepSeek API 调用异常" not in response.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_success(test_session, monkeypatch):
    """测试流式聊天接口正常返回并保存 assistant 消息。"""

    async def fake_chat_stream(messages, on_cost=None):
        yield "你好，"
        yield "这是测试回复。"

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        fake_chat_stream,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "session_id": test_session,
                "message": "你好",
            },
        )

    assert response.status_code == 200

    # 验证 SSE 内容
    assert 'data: {"content": "你好，"}' in response.text
    assert 'data: {"content": "这是测试回复。"}' in response.text
    assert "event: done" in response.text
    assert "event: error" not in response.text

    # 验证 Redis 会话历史
    messages = await session_manager.get_messages(test_session)

    assert messages[-2] == {
        "role": "user",
        "content": "你好",
    }
    assert messages[-1] == {
        "role": "assistant",
        "content": "你好，这是测试回复。",
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_model_error(test_session, monkeypatch):
    """测试流式聊天接口模型调用失败时发送 SSE error，并回滚用户消息。"""

    async def raise_model_error(messages, on_cost=None):
        yield "这段内容不会被正常输出"
        raise RuntimeError("模拟 DeepSeek 流式调用异常")

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        raise_model_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "session_id": test_session,
                "message": "测试流式异常",
            },
        )

    assert response.status_code == 200

    # 已输出的部分内容仍然可以被客户端接收
    assert "这段内容不会被正常输出" in response.text

    # 模型异常通过 SSE error 事件返回
    assert "event: error" in response.text
    assert "DeepSeek API 调用失败" in response.text

    # 异常时不能发送正常完成事件
    assert "event: done" not in response.text

    # 用户消息应该回滚，assistant 回复不能保存
    messages = await session_manager.get_messages(test_session)

    assert not any(
        message["role"] == "user" and message["content"] == "测试流式异常"
        for message in messages
    )

    assert not any(message["role"] == "assistant" for message in messages)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_session_not_found():
    """测试流式聊天接口在会话不存在时返回 HTTP 404。"""

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "session_id": "nonexistent-stream-session",
                "message": "你好",
            },
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "会话不存在或已过期，请创建新会话"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_lock_timeout(test_session, monkeypatch):
    """测试流式聊天接口获取会话锁超时时发送 SSE error。"""

    @asynccontextmanager
    async def raise_timeout(session_id):
        raise TimeoutError("模拟会话锁等待超时")
        yield

    monkeypatch.setattr(
        session_manager,
        "session_lock",
        raise_timeout,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "session_id": test_session,
                "message": "测试流式锁超时",
            },
        )

    assert response.status_code == 200
    assert "event: error" in response.text
    assert "会话正在处理中，请稍后重试" in response.text
    assert "event: done" not in response.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_lock_renewal_failure(test_session, monkeypatch):
    """测试流式聊天接口锁续期失败时发送 SSE error。"""

    @asynccontextmanager
    async def raise_lock_renewal_error(session_id):
        raise LockRenewalError("模拟会话锁续期失败")
        yield

    monkeypatch.setattr(
        session_manager,
        "session_lock",
        raise_lock_renewal_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "session_id": test_session,
                "message": "测试流式锁续期失败",
            },
        )

    assert response.status_code == 200
    assert "event: error" in response.text
    assert "会话锁续期失败" in response.text
    assert "event: done" not in response.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_creates_session_when_session_id_missing(monkeypatch):
    """测试普通聊天接口在没有 session_id 时自动创建会话。"""

    async def fake_chat_async(messages):
        return "这是自动创建会话的测试回复", 0.001

    monkeypatch.setattr(
        llm_service,
        "chat_async_with_cost",
        fake_chat_async,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "message": "你好",
            },
        )

    assert response.status_code == 200

    data = response.json()

    assert data["session_id"]
    assert data["answer"] == "这是自动创建会话的测试回复"

    # 验证自动创建的会话确实写入 Redis
    messages = await session_manager.get_messages(data["session_id"])

    assert messages[-2] == {
        "role": "user",
        "content": "你好",
    }

    assert messages[-1] == {
        "role": "assistant",
        "content": "这是自动创建会话的测试回复",
    }

    # 清理本测试创建的会话
    await session_manager.delete_session(data["session_id"])


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_creates_session_when_session_id_missing(monkeypatch):
    """测试流式聊天接口在没有 session_id 时自动创建会话。"""

    async def fake_chat_stream(messages, on_cost=None):
        yield "这是"
        yield "自动创建会话的流式回复"

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        fake_chat_stream,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "message": "你好",
            },
        )

    assert response.status_code == 200
    assert "event: done" in response.text
    assert "event: error" not in response.text

    # 从 SSE 响应中确认自动生成的 session_id
    # 当前 SSE 响应不返回 session_id，因此通过 Redis 无法直接定位会话。


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_rollback_failure(test_session, monkeypatch, caplog):
    """测试模型调用失败且用户消息回滚失败时，API 仍返回 502。"""

    async def raise_model_error(messages):
        raise RuntimeError("模拟模型调用异常")

    async def raise_rollback_error(session_id, role, content):
        raise RuntimeError("模拟消息回滚异常")

    monkeypatch.setattr(
        llm_service,
        "chat_async_with_cost",
        raise_model_error,
    )

    monkeypatch.setattr(
        session_manager,
        "remove_message",
        raise_rollback_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": test_session,
                "message": "测试回滚失败",
            },
        )

    assert response.status_code == 502

    # 原始异常不会泄露给客户端
    assert "模拟模型调用异常" not in response.text
    assert "模拟消息回滚异常" not in response.text

    # 回滚异常应该被记录
    assert "回滚用户消息失败" in caplog.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_concurrency_rollback_failure(
    test_session,
    monkeypatch,
    caplog,
):
    """全局并发控制失败且用户消息回滚失败时，仍返回 503。"""

    async def raise_concurrency_error(messages):
        raise ConcurrencyLimitTimeout("模拟并发许可超时")

    async def raise_rollback_error(session_id, role, content):
        raise RuntimeError("模拟回滚失败")

    monkeypatch.setattr(
        llm_service,
        "chat_async_with_cost",
        raise_concurrency_error,
    )
    monkeypatch.setattr(
        session_manager,
        "remove_message",
        raise_rollback_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": test_session,
                "message": "测试全局并发回滚失败",
            },
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "模型服务当前繁忙，请稍后重试"
    assert "全局并发控制失败后回滚用户消息失败" in caplog.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_app_lifespan(monkeypatch):
    """测试应用启动和关闭生命周期。"""

    ping_mock = AsyncMock()
    close_mock = AsyncMock()

    monkeypatch.setattr(redis_client, "ping", ping_mock)
    monkeypatch.setattr(redis_client, "aclose", close_mock)

    async with app.router.lifespan_context(app):
        ping_mock.assert_awaited_once()
        close_mock.assert_not_awaited()

    close_mock.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_cancelled_error(
    test_session,
    monkeypatch,
    caplog,
):
    """测试流式生成器收到取消信号时记录日志并重新抛出。"""

    async def cancelled_stream(messages, on_cost=None):
        raise asyncio.CancelledError()
        yield

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        cancelled_stream,
    )

    from app.models.chat import ChatRequest

    request = ChatRequest(
        session_id=test_session,
        message="测试客户端取消",
    )
    http_request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/chat/stream",
            "headers": [],
            "query_string": b"",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("127.0.0.1", 12345),
        }
    )

    response = await chat_stream(request, http_request)

    with pytest.raises(asyncio.CancelledError):
        async for chunk in response.body_iterator:
            pass

    assert "流式生成器收到取消信号" in caplog.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_session_cost_record_failure(
    test_session,
    monkeypatch,
    caplog,
):
    """Session 成本记录失败不应影响正常聊天响应。"""

    mock_chat = AsyncMock(return_value=("这是测试回复", 0.001))

    async def raise_cost_error(session_id, cost):
        raise RuntimeError("模拟成本记录失败")

    monkeypatch.setattr(
        llm_service,
        "chat_async_with_cost",
        mock_chat,
    )
    monkeypatch.setattr(
        session_manager,
        "add_session_cost",
        raise_cost_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat",
            json={
                "session_id": test_session,
                "message": "测试成本记录失败",
            },
        )

    assert response.status_code == 200
    assert response.json()["answer"] == "这是测试回复"
    assert "记录 Session 成本失败" in caplog.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_cost_callback_and_record_failure(
    test_session,
    monkeypatch,
    caplog,
):
    """测试流式成本回调累计，以及成本记录失败时仍正常完成 SSE。"""

    async def fake_chat_stream(messages, on_cost=None):
        if on_cost is not None:
            on_cost(0.001)
            on_cost(0.002)

        yield "这是流式测试回复"

    cost_mock = AsyncMock(side_effect=RuntimeError("模拟流式成本记录失败"))

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        fake_chat_stream,
    )
    monkeypatch.setattr(
        session_manager,
        "add_session_cost",
        cost_mock,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "session_id": test_session,
                "message": "测试流式成本累计",
            },
        )

    assert response.status_code == 200
    assert "event: done" in response.text
    assert "event: error" not in response.text

    cost_mock.assert_awaited_once()

    recorded_session_id, recorded_cost = cost_mock.await_args.args

    assert recorded_session_id == test_session
    assert recorded_cost == pytest.approx(0.003)
    assert "记录流式 Session 成本失败" in caplog.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_concurrency_rollback_failure(
    test_session,
    monkeypatch,
    caplog,
):
    """流式全局并发失败且用户消息回滚失败时，仍发送 SSE error。"""

    async def raise_concurrency_error(messages, on_cost=None):
        raise ConcurrencyLimitTimeout("模拟流式并发许可超时")
        yield "unreachable"

    async def raise_rollback_error(session_id, role, content):
        raise RuntimeError("模拟流式回滚失败")

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        raise_concurrency_error,
    )
    monkeypatch.setattr(
        session_manager,
        "remove_message",
        raise_rollback_error,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/chat/stream",
            json={
                "session_id": test_session,
                "message": "测试流式并发回滚失败",
            },
        )

    assert response.status_code == 200
    assert "event: error" in response.text
    assert "模型服务当前繁忙，请稍后重试" in response.text
    assert "event: done" not in response.text

    assert "流式全局并发控制失败后回滚用户消息失败" in caplog.text


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_unhandled_generator_exception(
    test_session,
    monkeypatch,
):
    """测试流式生成器未处理异常时设置错误状态并重新抛出。"""

    @asynccontextmanager
    async def raise_unexpected_error(session_id):
        raise RuntimeError("模拟未处理的生成器异常")
        yield

    monkeypatch.setattr(
        session_manager,
        "session_lock",
        raise_unexpected_error,
    )

    request = ChatRequest(
        session_id=test_session,
        message="测试外层异常",
    )

    http_request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/chat/stream",
            "headers": [],
            "query_string": b"",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("127.0.0.1", 12345),
        }
    )

    response = await chat_stream(request, http_request)

    with pytest.raises(
        RuntimeError,
        match="模拟未处理的生成器异常",
    ):
        async for chunk in response.body_iterator:
            pass
