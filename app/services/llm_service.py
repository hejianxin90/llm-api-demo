import time

from openai import OpenAI, AsyncOpenAI

from app.core.config import settings
from app.core.metrics import (
    LLM_REQUESTS_TOTAL,
    LLM_REQUEST_DURATION,
    LLM_ERRORS_TOTAL,
    LLM_TOKENS_TOTAL,
)


class LLMService:
    def __init__(self):
        # 普通聊天：同步客户端
        self.client = OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=str(settings.deepseek_base_url),
        )

        # 流式聊天：异步客户端
        self.async_client = AsyncOpenAI(
            api_key=settings.deepseek_api_key,
            base_url=str(settings.deepseek_base_url),
        )

    @staticmethod
    def _record_usage(usage) -> None:
        """记录模型返回的 Token 用量。"""

        if usage is None:
            return

        prompt_tokens = getattr(usage, "prompt_tokens", None)
        completion_tokens = getattr(usage, "completion_tokens", None)

        if isinstance(prompt_tokens, int) and prompt_tokens > 0:
            LLM_TOKENS_TOTAL.labels(direction="input").inc(prompt_tokens)

        if isinstance(completion_tokens, int) and completion_tokens > 0:
            LLM_TOKENS_TOTAL.labels(direction="output").inc(
                completion_tokens
            )

    def chat(self, messages: list[dict]) -> str:
        """普通非流式模型调用"""

        start_time = time.perf_counter()
        method = "chat"

        LLM_REQUESTS_TOTAL.labels(method=method).inc()

        try:
            response = self.client.chat.completions.create(
                model=settings.deepseek_model,
                messages=messages,
                stream=False,
                extra_body={"thinking": {"type": "disabled"}},
            )

            self._record_usage(getattr(response, "usage", None))

            return response.choices[0].message.content or ""

        except Exception:
            LLM_ERRORS_TOTAL.labels(method=method).inc()
            raise

        finally:
            LLM_REQUEST_DURATION.labels(method=method).observe(
                time.perf_counter() - start_time
            )

    async def chat_async(self, messages: list[dict]) -> str:
        """异步非流式模型调用"""

        start_time = time.perf_counter()
        method = "chat_async"

        LLM_REQUESTS_TOTAL.labels(method=method).inc()

        try:
            response = await self.async_client.chat.completions.create(
                model=settings.deepseek_model,
                messages=messages,
                stream=False,
                extra_body={"thinking": {"type": "disabled"}},
            )

            self._record_usage(getattr(response, "usage", None))

            return response.choices[0].message.content or ""

        except Exception:
            LLM_ERRORS_TOTAL.labels(method=method).inc()
            raise

        finally:
            LLM_REQUEST_DURATION.labels(method=method).observe(
                time.perf_counter() - start_time
            )

    async def chat_stream(self, messages: list[dict]):
        """异步流式模型调用"""

        start_time = time.perf_counter()
        method = "chat_stream"

        LLM_REQUESTS_TOTAL.labels(method=method).inc()

        try:
            stream = await self.async_client.chat.completions.create(
                model=settings.deepseek_model,
                messages=messages,
                stream=True,
                stream_options={"include_usage": True},
                extra_body={"thinking": {"type": "disabled"}},
            )

            try:
                async for chunk in stream:
                    usage = getattr(chunk, "usage", None)

                    if usage is not None:
                        self._record_usage(usage)

                    # 最后的 usage chunk 可能没有 choices
                    choices = getattr(chunk, "choices", None)

                    if not choices:
                        continue

                    content = choices[0].delta.content

                    if content:
                        yield content

            finally:
                await stream.close()

        except Exception:
            LLM_ERRORS_TOTAL.labels(method=method).inc()
            raise

        finally:
            LLM_REQUEST_DURATION.labels(method=method).observe(
                time.perf_counter() - start_time
            )


# 创建全局模型服务实例
llm_service = LLMService()
