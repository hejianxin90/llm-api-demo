import asyncio

import httpx
import pytest
import uvicorn


async def start_uvicorn(app):
    """启动临时 Uvicorn 服务，返回 server、task 和端口。"""
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        log_level="warning",
        lifespan="off",
    )

    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())

    for _ in range(100):
        if server.started and server.servers:
            sockets = server.servers[0].sockets
            if sockets:
                port = sockets[0].getsockname()[1]
                return server, server_task, port

        if server_task.done():
            await server_task
            raise RuntimeError("Uvicorn 服务启动失败")

        await asyncio.sleep(0.05)

    server.should_exit = True
    await asyncio.wait_for(server_task, timeout=10)
    raise TimeoutError("等待 Uvicorn 服务启动超时")


async def stop_uvicorn(server, server_task):
    """关闭 Uvicorn，并在超时时强制取消。"""
    server.should_exit = True

    try:
        await asyncio.wait_for(
            asyncio.shield(server_task),
            timeout=5,
        )
    except TimeoutError:
        server_task.cancel()

        try:
            await server_task
        except asyncio.CancelledError:
            pass


def create_probe_app(disconnect_received):
    """创建一个最小 ASGI 流式响应应用。"""

    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream"),
                    (b"connection", b"close"),
                ],
            }
        )

        await send(
            {
                "type": "http.response.body",
                "body": b"data: hello\n\n",
                "more_body": True,
            }
        )

        try:
            while True:
                message = await receive()

                if message["type"] == "http.disconnect":
                    disconnect_received.set()
                    return

        except asyncio.CancelledError:
            raise

    return app


@pytest.mark.asyncio
async def test_uvicorn_detects_client_disconnect():
    """原生 TCP 客户端关闭连接后，Uvicorn 应收到 http.disconnect。"""

    disconnect_received = asyncio.Event()
    app = create_probe_app(disconnect_received)

    server, server_task, port = await start_uvicorn(app)

    writer = None

    try:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1",
            port,
        )

        request = (
            f"GET / HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        )

        writer.write(request.encode("ascii"))
        await writer.drain()

        await asyncio.wait_for(
            reader.readuntil(b"\r\n\r\n"),
            timeout=5,
        )

        # 读取一部分响应，确保服务端已经开始发送数据。
        await asyncio.wait_for(
            reader.read(1),
            timeout=5,
        )

        # 主动关闭 TCP 连接。
        writer.close()
        await writer.wait_closed()
        writer = None

        await asyncio.wait_for(
            disconnect_received.wait(),
            timeout=5,
        )

    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

        await stop_uvicorn(server, server_task)


@pytest.mark.asyncio
@pytest.mark.skip(
    reason=(
        "诊断测试：当前 HTTPX/Uvicorn/Starlette 组合下，"
        "关闭 HTTPX 流式响应未观察到 ASGI http.disconnect；"
        "真实断开行为已由原生 TCP 集成测试覆盖。"
    )
)
async def test_httpx_stream_close_disconnect():
    """检查 HTTPX 关闭响应后，底层连接是否真正断开。"""

    disconnect_received = asyncio.Event()
    app = create_probe_app(disconnect_received)

    server, server_task, port = await start_uvicorn(app)

    client = httpx.AsyncClient(
        timeout=10,
        limits=httpx.Limits(
            max_connections=1,
            max_keepalive_connections=0,
        ),
    )

    try:
        url = f"http://127.0.0.1:{port}/"

        async with client.stream(
            "GET",
            url,
            headers={"Connection": "close"},
        ) as response:

            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    break

        # 观察服务端是否收到 disconnect。
        try:
            await asyncio.wait_for(
                disconnect_received.wait(),
                timeout=3,
            )

        except TimeoutError:
            # 再显式关闭 HTTPX 客户端。
            await client.aclose()

            try:
                await asyncio.wait_for(
                    disconnect_received.wait(),
                    timeout=3,
                )

            except TimeoutError:
                pytest.fail(
                    "HTTPX 关闭响应和客户端后，" "Uvicorn 仍未收到 http.disconnect"
                )

    finally:
        await client.aclose()
        await stop_uvicorn(server, server_task)
