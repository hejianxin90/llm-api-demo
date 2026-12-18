import uuid

from app.core.config import SYSTEM_PROMPT


class SessionManager:
    def __init__(self):
        # 暂时使用内存保存会话
        self.sessions = {}

    def create_session(self) -> str:
        """创建一个新的会话"""
        session_id = str(uuid.uuid4())

        self.sessions[session_id] = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT,
            }
        ]

        return session_id

    def get_messages(self, session_id: str) -> list[dict]:
        """获取会话历史，不存在时自动创建"""
        if session_id not in self.sessions:
            self.sessions[session_id] = [
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT,
                }
            ]

        return self.sessions[session_id]

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
    ):
        """添加一条消息"""
        messages = self.get_messages(session_id)

        messages.append({
            "role": role,
            "content": content,
        })

    def remove_last_message(self, session_id: str):
        """删除会话中的最后一条消息"""
        messages = self.get_messages(session_id)

        if len(messages) > 1:
            messages.pop()

    def trim_messages(self, session_id: str, max_messages: int = 20):
        """保留 system prompt 和最近的消息"""
        messages = self.get_messages(session_id)

        if len(messages) > max_messages + 1:
            self.sessions[session_id] = [
                messages[0]
            ] + messages[-max_messages:]

    def delete_session(self, session_id: str) -> bool:
        """删除一个会话"""
        if session_id not in self.sessions:
            return False

        del self.sessions[session_id]
        return True


# 创建全局会话管理器
session_manager = SessionManager()
