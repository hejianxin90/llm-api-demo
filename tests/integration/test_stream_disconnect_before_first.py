
import asyncio
import json
from urllib.parse import urlparse

import pytest

from app.core.redis_client import redis_client
from app.sessions.manager import session_manager
from app.services.llm_service import llm_service


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stream_disconnect_before_first(
    test_session,
    live_server,
    monkeypatch,
):
    """客户端在模型输出第一段内容前断开，应取消生成并释放锁。"""

    session_id = test_session

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_chat_stream(messages, on_cost=None):
        """模拟模型尚未输出内容时一直等待。"""
        started.set()

        try:
            await asyncio.Event().wait()
            yield "这段内容不应该被发送。"

        finally:
            cancelled.set()

    monkeypatch.setattr(
        llm_service,
        "chat_stream",
        fake_chat_stream,
    )

    parsed = urlparse(live_server)
    host = parsed.hostname
    port = parsed.port

    reader = None
    writer = None

    try:
        # 建立原生 TCP 连接。
        reader, writer = await asyncio.open_connection(
            host,
            port,
        )

        body = json.dumps(
            {
                "message": "请详细介绍 Kubernetes 的控制平面。",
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

        # 等待 HTTP 响应头。
        response_headers = await asyncio.wait_for(
            reader.readuntil(b"\r\n\r\n"),
            timeout=10,
        )


        assert b"200 OK" in response_headers

        # 等待服务端进入模型生成器。
        await asyncio.wait_for(
            started.wait(),
            timeout=5,
        )


        # 此时不读取任何 SSE 内容，直接断开 TCP。
        writer.close()
        await writer.wait_closed()
        writer = None


        # 等待模型生成器收到取消信号。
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


    # 验证未保存 assistant 回复。
    messages = await session_manager.get_messages(session_id)
    roles = [message["role"] for message in messages]

    assert "user" in roles
    assert "assistant" not in roles
