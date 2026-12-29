from unittest.mock import AsyncMock, MagicMock, patch
from unittest.mock import patch
import pytest
from app.core.config import settings

from app.services.llm_service import LLMService
from app.core.metrics import (
    LLM_TOKENS_TOTAL,
    LLM_REQUESTS_TOTAL,
    LLM_ERRORS_TOTAL,
    LLM_REQUEST_DURATION,
    LLM_CACHE_TOKENS_TOTAL,
    LLM_COST_TOTAL,
)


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
            yield MagicMock(choices=[MagicMock(delta=MagicMock(content=content))])

        if self.error:
            raise self.error


@pytest.fixture
def service():
    """创建一个不连接真实模型服务的 LLMService。"""
    with patch("app.services.llm_service.OpenAI"), patch(
        "app.services.llm_service.AsyncOpenAI"
    ):
        return LLMService()


@pytest.mark.unit
def test_chat_returns_content(service):
    """同步聊天正常返回模型内容。"""
    service.client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="你好"))]
    )

    result = service.chat([{"role": "user", "content": "你好"}])

    assert result == "你好"


@pytest.mark.unit
def test_chat_returns_empty_string_when_content_is_none(service):
    """同步聊天内容为 None 时返回空字符串。"""
    service.client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content=None))]
    )

    result = service.chat([{"role": "user", "content": "你好"}])

    assert result == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_async_returns_content(service):
    """异步聊天正常返回模型内容。"""
    service.async_client.chat.completions.create = AsyncMock(
        return_value=MagicMock(
            choices=[MagicMock(message=MagicMock(content="异步回答"))]
        )
    )

    result = await service.chat_async([{"role": "user", "content": "你好"}])

    assert result == "异步回答"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_async_returns_empty_string_when_content_is_none(service):
    """异步聊天内容为 None 时返回空字符串。"""
    service.async_client.chat.completions.create = AsyncMock(
        return_value=MagicMock(choices=[MagicMock(message=MagicMock(content=None))])
    )

    result = await service.chat_async([{"role": "user", "content": "你好"}])

    assert result == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_returns_chunks(service):
    """流式聊天正常输出多个文本片段，并关闭 stream。"""
    stream = FakeStream(["你好", "世界"])

    service.async_client.chat.completions.create = AsyncMock(return_value=stream)

    result = [
        content
        async for content in service.chat_stream([{"role": "user", "content": "你好"}])
    ]

    assert result == ["你好", "世界"]
    stream.close.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_skips_empty_content(service):
    """流式聊天跳过空内容片段。"""
    stream = FakeStream(["你好", None, "", "世界"])

    service.async_client.chat.completions.create = AsyncMock(return_value=stream)

    result = [
        content
        async for content in service.chat_stream([{"role": "user", "content": "你好"}])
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

    service.async_client.chat.completions.create = AsyncMock(return_value=stream)

    async def consume():
        result = []
        async for content in service.chat_stream([{"role": "user", "content": "你好"}]):
            result.append(content)
        return result

    with pytest.raises(RuntimeError, match="模拟流式读取异常"):
        await consume()

    stream.close.assert_awaited_once()


def test_record_usage():
    usage = MagicMock(
        prompt_tokens=100,
        completion_tokens=50,
        prompt_cache_hit_tokens=60,
        prompt_cache_miss_tokens=40,
    )

    before_input = LLM_TOKENS_TOTAL.labels(direction="input")._value.get()

    before_output = LLM_TOKENS_TOTAL.labels(direction="output")._value.get()

    before_hit = LLM_CACHE_TOKENS_TOTAL.labels(cache_type="hit")._value.get()

    before_miss = LLM_CACHE_TOKENS_TOTAL.labels(cache_type="miss")._value.get()

    before_cost_hit = LLM_COST_TOTAL.labels(
        cost_type="input_cache_hit",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    before_cost_miss = LLM_COST_TOTAL.labels(
        cost_type="input_cache_miss",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    before_cost_output = LLM_COST_TOTAL.labels(
        cost_type="output",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    from unittest.mock import patch

    with patch.object(LLMService, "_is_peak_hours", return_value=False):
        LLMService._record_usage(
            usage,
            model=settings.deepseek_model,
        )

    after_input = LLM_TOKENS_TOTAL.labels(direction="input")._value.get()

    after_output = LLM_TOKENS_TOTAL.labels(direction="output")._value.get()
    after_hit = LLM_CACHE_TOKENS_TOTAL.labels(cache_type="hit")._value.get()

    after_miss = LLM_CACHE_TOKENS_TOTAL.labels(cache_type="miss")._value.get()
    after_cost_hit = LLM_COST_TOTAL.labels(
        cost_type="input_cache_hit",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    after_cost_miss = LLM_COST_TOTAL.labels(
        cost_type="input_cache_miss",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    after_cost_output = LLM_COST_TOTAL.labels(
        cost_type="output",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    assert after_cost_hit - before_cost_hit == pytest.approx(0.0000012)
    assert after_cost_miss - before_cost_miss == pytest.approx(0.00004)
    assert after_cost_output - before_cost_output == pytest.approx(0.0002)
    assert after_hit - before_hit == 60
    assert after_miss - before_miss == 40
    assert after_input - before_input == 100
    assert after_output - before_output == 50


def test_record_usage_peak_hours():
    usage = MagicMock(
        prompt_tokens=100,
        completion_tokens=50,
        prompt_cache_hit_tokens=60,
        prompt_cache_miss_tokens=40,
    )

    before_hit = LLM_COST_TOTAL.labels(
        cost_type="input_cache_hit",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    before_miss = LLM_COST_TOTAL.labels(
        cost_type="input_cache_miss",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    before_output = LLM_COST_TOTAL.labels(
        cost_type="output",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    with patch.object(LLMService, "_is_peak_hours", return_value=True):
        LLMService._record_usage(
            usage,
            model=settings.deepseek_model,
        )

    after_hit = LLM_COST_TOTAL.labels(
        cost_type="input_cache_hit",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    after_miss = LLM_COST_TOTAL.labels(
        cost_type="input_cache_miss",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    after_output = LLM_COST_TOTAL.labels(
        cost_type="output",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    assert after_hit - before_hit == pytest.approx(0.0000024)
    assert after_miss - before_miss == pytest.approx(0.00008)
    assert after_output - before_output == pytest.approx(0.0004)


def test_chat_increments_request_counter(service):
    before = LLM_REQUESTS_TOTAL.labels(method="chat")._value.get()

    service.client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="Hello"))],
        usage=None,
    )

    result = service.chat([{"role": "user", "content": "Hi"}])

    after = LLM_REQUESTS_TOTAL.labels(method="chat")._value.get()

    assert result == "Hello"
    assert after - before == 1


def test_chat_records_request_duration(service):
    def get_count():
        for metric in LLM_REQUEST_DURATION.collect():
            for sample in metric.samples:
                if (
                    sample.name == "llm_request_duration_seconds_count"
                    and sample.labels.get("method") == "chat"
                ):
                    return sample.value
        return 0

    before_count = get_count()

    service.client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="Hello"))],
        usage=None,
    )

    result = service.chat([{"role": "user", "content": "Hi"}])

    after_count = get_count()

    assert result == "Hello"
    assert after_count - before_count == 1


def test_chat_increments_error_counter(service):
    before = LLM_ERRORS_TOTAL.labels(method="chat")._value.get()

    service.client.chat.completions.create.side_effect = RuntimeError(
        "DeepSeek API error"
    )

    with pytest.raises(RuntimeError, match="DeepSeek API error"):
        service.chat([{"role": "user", "content": "Hi"}])

    after = LLM_ERRORS_TOTAL.labels(method="chat")._value.get()

    assert after - before == 1


@pytest.mark.asyncio
async def test_chat_async_increments_request_counter(service):
    before = LLM_REQUESTS_TOTAL.labels(method="chat_async")._value.get()

    service.async_client.chat.completions.create = AsyncMock(
        return_value=MagicMock(
            choices=[MagicMock(message=MagicMock(content="Hello"))],
            usage=None,
        )
    )

    result = await service.chat_async([{"role": "user", "content": "Hi"}])

    after = LLM_REQUESTS_TOTAL.labels(method="chat_async")._value.get()

    assert result == "Hello"
    assert after - before == 1


@pytest.mark.asyncio
async def test_chat_async_increments_error_counter(service):
    before = LLM_ERRORS_TOTAL.labels(method="chat_async")._value.get()

    service.async_client.chat.completions.create = AsyncMock(
        side_effect=RuntimeError("DeepSeek API error")
    )

    with pytest.raises(RuntimeError, match="DeepSeek API error"):
        await service.chat_async([{"role": "user", "content": "Hi"}])

    after = LLM_ERRORS_TOTAL.labels(method="chat_async")._value.get()

    assert after - before == 1


@pytest.mark.asyncio
async def test_chat_stream_increments_request_counter(service):
    before = LLM_REQUESTS_TOTAL.labels(method="chat_stream")._value.get()

    fake_stream = FakeStream(["Hello", " World"])

    service.async_client.chat.completions.create = AsyncMock(return_value=fake_stream)

    result = [
        chunk
        async for chunk in service.chat_stream([{"role": "user", "content": "Hi"}])
    ]

    after = LLM_REQUESTS_TOTAL.labels(method="chat_stream")._value.get()

    assert result == ["Hello", " World"]
    assert after - before == 1
    fake_stream.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_chat_stream_increments_error_counter(service):
    before = LLM_ERRORS_TOTAL.labels(method="chat_stream")._value.get()

    fake_stream = FakeStream(
        ["Hello"],
        error=RuntimeError("DeepSeek stream error"),
    )

    service.async_client.chat.completions.create = AsyncMock(return_value=fake_stream)

    with pytest.raises(RuntimeError, match="DeepSeek stream error"):
        async for _ in service.chat_stream([{"role": "user", "content": "Hi"}]):
            pass

    after = LLM_ERRORS_TOTAL.labels(method="chat_stream")._value.get()

    assert after - before == 1
    fake_stream.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_chat_stream_records_token_usage(service):
    before_input = LLM_TOKENS_TOTAL.labels(direction="input")._value.get()

    before_output = LLM_TOKENS_TOTAL.labels(direction="output")._value.get()

    usage_chunk = MagicMock(
        choices=[],
        usage=MagicMock(
            prompt_tokens=120,
            completion_tokens=80,
        ),
    )

    class UsageStream:
        def __init__(self):
            self.close = AsyncMock()

        def __aiter__(self):
            async def generate():
                yield usage_chunk

            return generate()

    fake_stream = UsageStream()

    service.async_client.chat.completions.create = AsyncMock(return_value=fake_stream)

    result = [
        chunk
        async for chunk in service.chat_stream([{"role": "user", "content": "Hi"}])
    ]

    after_input = LLM_TOKENS_TOTAL.labels(direction="input")._value.get()

    after_output = LLM_TOKENS_TOTAL.labels(direction="output")._value.get()

    assert result == []
    assert after_input - before_input == 120
    assert after_output - before_output == 80
    fake_stream.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_chat_async_records_request_duration(service):
    def get_count():
        for metric in LLM_REQUEST_DURATION.collect():
            for sample in metric.samples:
                if (
                    sample.name == "llm_request_duration_seconds_count"
                    and sample.labels.get("method") == "chat_async"
                ):
                    return sample.value
        return 0

    before_count = get_count()

    service.async_client.chat.completions.create = AsyncMock(
        return_value=MagicMock(
            choices=[MagicMock(message=MagicMock(content="Hello"))],
            usage=None,
        )
    )

    result = await service.chat_async([{"role": "user", "content": "Hi"}])

    after_count = get_count()

    assert result == "Hello"
    assert after_count - before_count == 1


@pytest.mark.asyncio
async def test_chat_stream_records_request_duration(service):
    def get_count():
        for metric in LLM_REQUEST_DURATION.collect():
            for sample in metric.samples:
                if (
                    sample.name == "llm_request_duration_seconds_count"
                    and sample.labels.get("method") == "chat_stream"
                ):
                    return sample.value
        return 0

    before_count = get_count()

    fake_stream = FakeStream(["Hello", " World"])

    service.async_client.chat.completions.create = AsyncMock(return_value=fake_stream)

    result = [
        chunk
        async for chunk in service.chat_stream([{"role": "user", "content": "Hi"}])
    ]

    after_count = get_count()

    assert result == ["Hello", " World"]
    assert after_count - before_count == 1
    fake_stream.close.assert_awaited_once()


def test_record_usage_without_cache_tokens():
    usage = MagicMock(
        prompt_tokens=100,
        completion_tokens=50,
        prompt_cache_hit_tokens=None,
        prompt_cache_miss_tokens=None,
    )

    before_hit = LLM_COST_TOTAL.labels(
        cost_type="input_cache_hit",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    before_miss = LLM_COST_TOTAL.labels(
        cost_type="input_cache_miss",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    before_output = LLM_COST_TOTAL.labels(
        cost_type="output",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    with patch.object(LLMService, "_is_peak_hours", return_value=False):
        LLMService._record_usage(
            usage,
            model=settings.deepseek_model,
        )

    after_hit = LLM_COST_TOTAL.labels(
        cost_type="input_cache_hit",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    after_miss = LLM_COST_TOTAL.labels(
        cost_type="input_cache_miss",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    after_output = LLM_COST_TOTAL.labels(
        cost_type="output",
        currency="CNY",
        model=settings.deepseek_model,
    )._value.get()

    assert after_hit - before_hit == 0
    assert after_miss - before_miss == 0
    assert after_output - before_output == pytest.approx(0.0002)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_retries_when_stream_creation_fails(service):
    """创建 stream 失败时，应重试并最终成功。"""
    from openai import APITimeoutError
    import httpx

    request = httpx.Request(
        "POST",
        "https://api.deepseek.com/chat/completions",
    )
    stream = FakeStream(["成功"])

    service.async_client.chat.completions.create = AsyncMock(
        side_effect=[
            APITimeoutError(request=request),
            stream,
        ]
    )

    result = [
        chunk
        async for chunk in service.chat_stream([{"role": "user", "content": "Hi"}])
    ]

    assert result == ["成功"]
    assert service.async_client.chat.completions.create.await_count == 2
    stream.close.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_does_not_retry_after_output(service):
    """已经输出内容后发生异常，不应重新创建 stream。"""
    stream = FakeStream(
        ["第一段"],
        error=RuntimeError("流读取失败"),
    )

    service.async_client.chat.completions.create = AsyncMock(return_value=stream)

    received = []

    with pytest.raises(RuntimeError, match="流读取失败"):
        async for chunk in service.chat_stream([{"role": "user", "content": "Hi"}]):
            received.append(chunk)

    assert received == ["第一段"]
    service.async_client.chat.completions.create.assert_awaited_once()
    stream.close.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_closes_stream_on_cancellation(service):
    """流式消费被取消时，应关闭底层 stream。"""
    import asyncio

    started = asyncio.Event()

    class BlockingStream:
        def __init__(self):
            self.close = AsyncMock()

        def __aiter__(self):
            async def generate():
                yield MagicMock(
                    choices=[MagicMock(delta=MagicMock(content="第一段"))],
                    usage=None,
                )
                started.set()
                await asyncio.Event().wait()

            return generate()

    stream = BlockingStream()

    service.async_client.chat.completions.create = AsyncMock(return_value=stream)

    async def consume():
        async for _ in service.chat_stream([{"role": "user", "content": "Hi"}]):
            pass

    task = asyncio.create_task(consume())

    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    stream.close.assert_awaited_once()
    service.async_client.chat.completions.create.assert_awaited_once()

def test_is_peak_hours_returns_false_on_weekend(monkeypatch):
    """周六、周日不属于高峰计费时段。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.services.llm_service import LLMService

    class FakeDateTime:
        @classmethod
        def now(cls, tz=None):
            return datetime(
                2026,
                12,
                26,
                10,
                0,
                tzinfo=ZoneInfo("Asia/Shanghai"),
            )

    monkeypatch.setattr(
        "app.services.llm_service.datetime",
        FakeDateTime,
    )

    assert LLMService._is_peak_hours() is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chat_stream_calls_on_cost_callback(service):
    """收到 usage chunk 时，将计算出的成本传给 on_cost 回调。"""
    from unittest.mock import MagicMock

    costs = []

    usage = MagicMock()
    usage.prompt_tokens = 1000
    usage.completion_tokens = 500
    usage.prompt_cache_hit_tokens = 0
    usage.prompt_cache_miss_tokens = 1000

    class CostStream:
        def __init__(self):
            self.close = AsyncMock()

        def __aiter__(self):
            async def generate():
                yield MagicMock(
                    choices=[
                        MagicMock(
                            delta=MagicMock(content="回答"),
                        )
                    ],
                    usage=None,
                )
                yield MagicMock(
                    choices=[],
                    usage=usage,
                )

            return generate()

    stream = CostStream()

    service.async_client.chat.completions.create = AsyncMock(
        return_value=stream,
    )

    result = [
        chunk
        async for chunk in service.chat_stream(
            [{"role": "user", "content": "Hi"}],
            on_cost=costs.append,
        )
    ]

    assert result == ["回答"]
    assert len(costs) == 1
    assert isinstance(costs[0], float)
    assert costs[0] >= 0
    stream.close.assert_awaited_once()
