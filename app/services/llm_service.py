
from openai import OpenAI

from app.core.config import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
)


class LLMService:
    def __init__(self):
        self.client = OpenAI(
            api_key=DEEPSEEK_API_KEY,
            base_url=DEEPSEEK_BASE_URL,
        )

    def chat(self, messages: list[dict]) -> str:
        """普通非流式模型调用"""

        response = self.client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            messages=messages,
            stream=False,
            extra_body={"thinking": {"type": "disabled"}},
        )

        return response.choices[0].message.content or ""

    def chat_stream(self, messages: list[dict]):
        """流式模型调用"""

        response = self.client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            messages=messages,
            stream=True,
            extra_body={"thinking": {"type": "disabled"}},
        )

        for chunk in response:
            content = chunk.choices[0].delta.content

            if content:
                yield content


# 创建全局模型服务实例
llm_service = LLMService()
