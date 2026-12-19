
from openai import OpenAI, AsyncOpenAI

from app.core.config import settings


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

    def chat(self, messages: list[dict]) -> str:
        """普通非流式模型调用"""

        response = self.client.chat.completions.create(
            model=settings.deepseek_model,
            messages=messages,
            stream=False,
            extra_body={"thinking": {"type": "disabled"}},
        )

        return response.choices[0].message.content or ""

    async def chat_async(self, messages: list[dict]) -> str:
        response = await self.async_client.chat.completions.create(
            model=settings.deepseek_model,
            messages=messages,
            stream=False,
            extra_body={"thinking": {"type": "disabled"}},
        )

        return response.choices[0].message.content or ""

    async def chat_stream(self, messages: list[dict]):
        """异步流式模型调用"""

        stream = await self.async_client.chat.completions.create(
            model=settings.deepseek_model,
            messages=messages,
            stream=True,
            extra_body={"thinking": {"type": "disabled"}},
        )

        try:
            async for chunk in stream:
                content = chunk.choices[0].delta.content

                if content:
                    yield content
        finally:
            await stream.close()


# 创建全局模型服务实例
llm_service = LLMService()
