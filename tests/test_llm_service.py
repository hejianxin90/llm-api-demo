
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.llm_service import LLMService

class FakeStream:
    """用于测试的异步流对象。"""

    def __init__(self, contents, error=None):
        self.contents = contents
        self.error = error
        self.close = AsyncMock()

    def __aiter__(self):
        return self._generate()

    async def _generate(self):
        for content in self.contents:
            yield MagicMock(
                choices=[
                    MagicMock(delta=MagicMock(content=content))
                ]
            )

        if self.error:
            raise self.error

@pytest.fixture
def service():
    """创建一个不连接真实模型服务的 LLMService。"""
    with patch("app.services.llm_service.OpenAI"), \
         patch("app.services.llm_service.AsyncOpenAI"):
        return LLMService()


@pytest.mark.unit
def test_chat_returns_content(service):
    """同步聊天正常返回模型内容。"""
    service.client.chat.completions.create.return_value = MagicMock(
        choices=[
            MagicMock(message=MagicMock(content="你好"))
        ]
    )

    result = service.chat([{"role": "user", "content": "你好"}])

    assert result == "你好"


@pytest.mark.unit
def test_chat_returns_empty_string_when_content_is_none(service):
    """同步聊天内容为 None 时返回空字符串。"""
    service.client.chat.completions.create.return_value = MagicMock(
        choices=[
            MagicMock(message=MagicMock(content=None))
        ]
    )

    result = service.chat([{"role": "user", "content": "你好"}])

    assert result == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_async_returns_content(service):
    """异步聊天正常返回模型内容。"""
    service.async_client.chat.completions.create = AsyncMock(
        return_value=MagicMock(
            choices=[
                MagicMock(message=MagicMock(content="异步回答"))
            ]
        )
    )

    result = await service.chat_async(
        [{"role": "user", "content": "你好"}]
    )

    assert result == "异步回答"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_async_returns_empty_string_when_content_is_none(service):
    """异步聊天内容为 None 时返回空字符串。"""
    service.async_client.chat.completions.create = AsyncMock(
        return_value=MagicMock(
            choices=[
                MagicMock(message=MagicMock(content=None))
            ]
        )
    )

    result = await service.chat_async(
        [{"role": "user", "content": "你好"}]
    )

    assert result == ""



@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_returns_chunks(service):
    """流式聊天正常输出多个文本片段，并关闭 stream。"""
    stream = FakeStream(["你好", "世界"])

    service.async_client.chat.completions.create = AsyncMock(
        return_value=stream
    )

    result = [
        content
        async for content in service.chat_stream(
            [{"role": "user", "content": "你好"}]
        )
    ]

    assert result == ["你好", "世界"]
    stream.close.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_skips_empty_content(service):
    """流式聊天跳过空内容片段。"""
    stream = FakeStream(["你好", None, "", "世界"])

    service.async_client.chat.completions.create = AsyncMock(
        return_value=stream
    )

    result = [
        content
        async for content in service.chat_stream(
            [{"role": "user", "content": "你好"}]
        )
    ]

    assert result == ["你好", "世界"]
    stream.close.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_closes_stream_when_error_occurs(service):
    """流式读取发生异常时仍然关闭 stream。"""
    stream = FakeStream(
        ["第一段"],
        error=RuntimeError("模拟流式读取异常"),
    )

    service.async_client.chat.completions.create = AsyncMock(
        return_value=stream
    )

    async def consume():
        result = []
        async for content in service.chat_stream(
            [{"role": "user", "content": "你好"}]
        ):
            result.append(content)
        return result

    with pytest.raises(RuntimeError, match="模拟流式读取异常"):
        await consume()

    stream.close.assert_awaited_once()
