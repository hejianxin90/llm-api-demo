
import os
from dotenv import load_dotenv
from openai import OpenAI

# 1. 加载 .env 配置
load_dotenv()

# 2. 获取 API Key
api_key = os.getenv("DEEPSEEK_API_KEY")

if not api_key:
    raise ValueError("请检查 .env 中的 DEEPSEEK_API_KEY")

# 3. 创建 DeepSeek 客户端
client = OpenAI(
    api_key=api_key,
    base_url="https://api.deepseek.com"
)

# 4. 发送请求
response = client.chat.completions.create(
    model="deepseek-flash",
    messages=[
        {
            "role": "system",
            "content": "你是一名资深云计算架构师，请使用中文回答。"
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
