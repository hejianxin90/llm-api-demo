
import asyncio
import json

import pytest

from app.core.redis_client import redis_client
from app.sessions.manager import session_manager
from app.services.llm_service import llm_service


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_disconnect(test_session, live_server, monkeypatch):
    """客户端通过原生 TCP 断开流式连接后，服务端应取消生成并释放锁。"""

    session_id = test_session
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_chat_stream(messages, on_cost=None):
        try:
            started.set()
            yield "这是模拟的第一段回答。"

            # 持续等待，模拟模型还在生成。
            await asyncio.Event().wait()

        finally:
            cancelled.set()

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        fake_chat_stream,
    )

    # 从 live_server 提取 host 和 port。
    from urllib.parse import urlparse

    parsed = urlparse(live_server)
    host = parsed.hostname
    port = parsed.port

    reader = None
    writer = None

    try:
        reader, writer = await asyncio.open_connection(
            host,
            port,
        )

        body = json.dumps(
            {
                "message": "请详细介绍 Kubernetes 的架构。",
                "session_id": session_id,
            },
            ensure_ascii=False,
        ).encode("utf-8")

        request_headers = (
            "POST /chat/stream HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Accept: text/event-stream\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")

        writer.write(request_headers + body)
        await writer.drain()

        # 读取 HTTP 响应头。
        response_headers = await asyncio.wait_for(
            reader.readuntil(b"\r\n\r\n"),
            timeout=10,
        )


        assert b"200 OK" in response_headers

        # 等待模拟模型开始生成。
        await asyncio.wait_for(
            started.wait(),
            timeout=5,
        )

        # 读取 SSE 数据，直到第一段内容到达。
        received_data = False

        while True:
            line = await asyncio.wait_for(
                reader.readline(),
                timeout=10,
            )

            if not line:
                break


            if line.startswith(b"data:"):
                received_data = True
                break

        assert received_data

        # 真正关闭 TCP 连接。
        writer.close()
        await writer.wait_closed()
        writer = None


        # 验证服务端生成器收到取消信号。
        await asyncio.wait_for(
            cancelled.wait(),
            timeout=5,
        )


    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    # 等待 Redis 锁释放。
    lock_key = f"session_lock:{session_id}"

    async def wait_for_lock_release():
        while await redis_client.exists(lock_key):
            await asyncio.sleep(0.1)

    await asyncio.wait_for(
        wait_for_lock_release(),
        timeout=10,
    )

    messages = await session_manager.get_messages(session_id)
    roles = [message["role"] for message in messages]

    assert "user" in roles
    assert "assistant" not in roles
