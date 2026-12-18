
import uuid
import json
import requests

API_URL = "http://127.0.0.1:8000/chat/stream"

# 客户端创建一个会话 ID
session_id = str(uuid.uuid4())

print("DeepSeek 流式聊天客户端已启动")
print("输入 exit 退出，输入 new 开始新会话\n")

while True:
    user_input = input("你：").strip()

    if not user_input:
        continue

    if user_input.lower() == "exit":
        print("再见！")
        break

    if user_input.lower() == "new":
        session_id = str(uuid.uuid4())
        print("已创建新会话！\n")
        continue

    payload = {
        "session_id": session_id,
        "message": user_input
    }

    print("\nDeepSeek：", end="", flush=True)

    try:
        with requests.post(
            API_URL,
            json=payload,
            stream=True,
            timeout=(10, 180)
        ) as response:

            response.raise_for_status()
            response.encoding = "utf-8"

            for line in response.iter_lines(decode_unicode=True):

                if not line:
                    continue

                if line.startswith("event:"):
                    event_type = line[6:].strip()

                    if event_type == "done":
                        print("\n")
                    continue

                if line.startswith("data:"):
                    data = line[5:].strip()

                    if data == "[DONE]":
                        continue

                    result = json.loads(data)

                    if "content" in result:
                        print(result["content"], end="", flush=True)

                    elif "error" in result:
                        print("\n服务端错误：" + result["error"])

    except requests.exceptions.RequestException as e:
        print(f"\n请求失败：{e}")

    except Exception as e:
        print(f"\n处理响应时发生错误：{e}")

    print()
