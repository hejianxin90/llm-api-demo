from app.services.llm_service import llm_service
from app.sessions.manager import session_manager


# 创建命令行会话
session_id = session_manager.create_session()

# 获取会话历史
messages = session_manager.get_messages(session_id)

print("DeepSeek AI 助手已启动！")
print("输入 exit 退出，输入 clear 清空对话。\n")

while True:
    user_input = input("你：").strip()

    if not user_input:
        continue

    if user_input.lower() == "exit":
        print("再见！")
        break

    if user_input.lower() == "clear":
        session_manager.delete_session(session_id)
        session_id = session_manager.create_session()
        messages = session_manager.get_messages(session_id)

        print("对话历史已清空。\n")
        continue

    # 保存用户问题
    session_manager.add_message(
        session_id,
        "user",
        user_input,
    )

    try:
        answer = llm_service.chat(messages)
        # 保存模型回答
        session_manager.add_message(
            session_id,
            "assistant",
            answer,
        )

        print(f"\nDeepSeek：{answer}\n")

    except Exception as e:
        # 请求失败时，撤销刚才添加的用户消息
        session_manager.remove_last_message(session_id)
        print(f"\n请求失败：{e}\n")
