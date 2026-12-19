import os
from app.core.config import settings
from openai import OpenAI




# 3. 创建 DeepSeek 客户端
client = OpenAI(
    api_key=settings.deepseek_api_key,
    base_url=str(settings.deepseek_base_url),
)

# 4. 发送请求
response = client.chat.completions.create(
    model=settings.deepseek_model,
    messages=[
        {
            "role": "system",
            "content":  settings.system_prompt
        },
        {
            "role": "user",
            "content": "请介绍 Kubernetes 的核心架构。"
        }
    ],
    stream=False,
    extra_body={
        "thinking": {"type": "disabled"}
    }
)

# 5. 获取回答
answer = response.choices[0].message.content

# 6. 输出结果
print("\n========== DeepSeek 回答 ==========\n")
print(answer)

# 7. 输出 Token 使用量
print("\n========== Token 使用情况 ==========")
print(response.usage)
