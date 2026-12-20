
import pytest

from app.sessions.manager import session_manager


@pytest.mark.integration
@pytest.mark.asyncio
async def test_remove_last_matching_message(test_session):
    session_id = test_session

    # 添加两条相同的 user 消息
    await session_manager.add_message(
        session_id,
        "user",
        "你好",
    )
    await session_manager.add_message(
        session_id,
        "user",
        "你好",
    )

    # 删除最后一条匹配消息
    await session_manager.remove_message(
        session_id,
        "user",
        "你好",
    )

    # 读取剩余消息
    messages = await session_manager.get_messages(session_id)

    # 验证 system 消息仍然存在
    assert messages[0]["role"] == "system"

    # 验证只剩一条 user 消息
    assert len(messages) == 2

    # 验证剩余消息内容正确
    assert messages[1] == {
        "role": "user",
        "content": "你好",
    }
