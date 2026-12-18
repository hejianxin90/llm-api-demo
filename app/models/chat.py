
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(
        min_length=1,
        max_length=10000,
        description="用户发送的消息",
    )
    session_id: str | None = Field(
        default=None,
        description="会话 ID，不提供时自动创建",
    )


class ChatResponse(BaseModel):
    session_id: str
    answer: str
    model: str
