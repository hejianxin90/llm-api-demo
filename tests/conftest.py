import asyncio
import socket

import pytest_asyncio
import uvicorn

from api import app
from app.sessions.manager import session_manager
from app.core.redis_client import redis_client


@pytest_asyncio.fixture
async def test_session():
    """创建独立 Redis 测试会话，并在测试结束后清理。"""
    session_id = await session_manager.create_session()

    yield session_id

    await redis_client.delete(f"session:{session_id}")
    await redis_client.delete(f"session_lock:{session_id}")


@pytest_asyncio.fixture
async def live_server():
    """启动真实 HTTP 服务，供流式断开集成测试使用。"""

    # 使用系统分配的空闲端口，避免端口冲突
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        lifespan="off",
        log_level="warning",
    )

    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())

    # 等待服务启动
    for _ in range(100):
        if server.started:
            break

        if server_task.done():
            await server_task

        await asyncio.sleep(0.05)
    else:
        server.should_exit = True
        await server_task
        raise RuntimeError("测试 FastAPI 服务启动超时")

    yield f"http://127.0.0.1:{port}"

    # 关闭服务
    server.should_exit = True
    try:
        await asyncio.wait_for(server_task, timeout=10)
    except asyncio.TimeoutError:
        server.force_exit = True
        server_task.cancel()

        try:
            await server_task
        except asyncio.CancelledError:
            pass

        raise RuntimeError("测试 Uvicorn 服务关闭超时")


@pytest_asyncio.fixture(autouse=True)
async def isolate_rate_limit():
    """每个测试前后清理本机 IP 的限流计数，避免测试互相影响。"""

    key = "rate_limit:chat:127.0.0.1"

    await redis_client.delete(key)

    yield

    await redis_client.delete(key)
