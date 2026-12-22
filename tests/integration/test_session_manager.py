import pytest
from app.core.config import settings
from app.core.redis_client import redis_client
from app.core.config import settings
from app.sessions.manager import session_manager


@pytest.mark.integration
@pytest.mark.asyncio
async def test_create_session(test_session):
    """创建会话后，应该包含 system 消息并设置 TTL。"""

    messages = await session_manager.get_messages(test_session)

    assert len(messages) == 1
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == settings.system_prompt

    ttl = await redis_client.ttl(f"session:{test_session}")

    assert 0 < ttl <= settings.session_ttl


@pytest.mark.integration
@pytest.mark.asyncio
async def test_add_and_get_message(test_session):
    """添加消息后，可以正确读取历史。"""

    await session_manager.add_message(
        test_session,
        "user",
        "你好",
    )

    messages = await session_manager.get_messages(test_session)

    assert messages[-1] == {
        "role": "user",
        "content": "你好",
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_get_messages_for_missing_session():
    """读取不存在的会话时，应该抛出 ValueError。"""

    session_id = "missing-test-session"

    await redis_client.delete(f"session:{session_id}")

    with pytest.raises(ValueError, match="会话不存在或已过期"):
        await session_manager.get_messages(session_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_remove_last_message(test_session):
    """删除最后一条消息，但不能删除 system 消息。"""

    await session_manager.add_message(
        test_session,
        "user",
        "第一条消息",
    )

    await session_manager.add_message(
        test_session,
        "assistant",
        "第二条消息",
    )

    await session_manager.remove_last_message(test_session)

    messages = await session_manager.get_messages(test_session)

    assert len(messages) == 2
    assert messages[-1] == {
        "role": "user",
        "content": "第一条消息",
    }

    await session_manager.remove_last_message(test_session)

    messages = await session_manager.get_messages(test_session)

    assert len(messages) == 1
    assert messages[0]["role"] == "system"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_delete_session(test_session):
    """删除会话后，Redis 中的会话数据和成本记录都应被删除。"""

    # 模拟已有的 Session 成本记录
    await redis_client.set(
        f"session_cost:{test_session}",
        "0.001",
    )

    result = await session_manager.delete_session(test_session)

    assert result is True

    session_exists = await redis_client.exists(f"session:{test_session}")
    cost_exists = await redis_client.exists(f"session_cost:{test_session}")

    assert session_exists == 0
    assert cost_exists == 0

    # 清理测试数据
    await redis_client.delete(
        f"session:{test_session}",
        f"session_cost:{test_session}",
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_trim_messages(test_session):
    """裁剪历史消息时，保留 system 消息和最近的消息。"""

    for i in range(1, 26):
        await session_manager.add_message(
            test_session,
            "user",
            f"消息{i}",
        )

    await session_manager.trim_messages(
        test_session,
        max_messages=20,
    )

    messages = await session_manager.get_messages(test_session)

    assert len(messages) == 21
    assert messages[0]["role"] == "system"
    assert messages[1]["content"] == "消息6"
    assert messages[-1]["content"] == "消息25"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_remove_message(test_session):
    """精确删除最后一条匹配指定角色和内容的消息。"""

    await session_manager.add_message(
        test_session,
        "user",
        "你好",
    )

    await session_manager.add_message(
        test_session,
        "assistant",
        "你好",
    )

    await session_manager.add_message(
        test_session,
        "user",
        "你好",
    )

    await session_manager.remove_message(
        test_session,
        "user",
        "你好",
    )

    messages = await session_manager.get_messages(test_session)

    assert len(messages) == 3
    assert messages[1] == {
        "role": "user",
        "content": "你好",
    }
    assert messages[2] == {
        "role": "assistant",
        "content": "你好",
    }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_add_message_refreshes_ttl(test_session):
    """添加消息后，会话 TTL 应重新设置。"""

    key = f"session:{test_session}"

    # 先将 TTL 人为缩短
    await redis_client.expire(key, 5)

    old_ttl = await redis_client.ttl(key)

    assert 0 < old_ttl <= 5

    # 添加消息，触发 TTL 刷新
    await session_manager.add_message(
        test_session,
        "user",
        "刷新过期时间",
    )

    new_ttl = await redis_client.ttl(key)

    assert new_ttl > old_ttl
    assert new_ttl <= settings.session_ttl


@pytest.mark.integration
@pytest.mark.asyncio
async def test_delete_nonexistent_session():
    """删除不存在的会话应返回 False。"""
    result = await session_manager.delete_session("nonexistent-session-id")

    assert result is False


@pytest.mark.integration
@pytest.mark.asyncio
async def test_remove_last_message_preserves_system(test_session):
    """只有 system 消息时，不应将其删除。"""
    await session_manager.remove_last_message(test_session)

    messages = await session_manager.get_messages(test_session)

    assert len(messages) == 1
    assert messages[0]["role"] == "system"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_add_session_cost_accumulates_and_refreshes_ttl(test_session):
    """Session 成本应正确累加，并刷新 TTL。"""

    key = f"session_cost:{test_session}"

    await session_manager.add_session_cost(test_session, 0.001)

    first_cost = float(await redis_client.get(key))
    assert first_cost == pytest.approx(0.001)

    # 缩短成本记录 TTL，方便验证刷新行为
    await redis_client.expire(key, 5)
    old_ttl = await redis_client.ttl(key)

    await session_manager.add_session_cost(test_session, 0.002)

    total_cost = float(await redis_client.get(key))
    new_ttl = await redis_client.ttl(key)

    assert total_cost == pytest.approx(0.003)
    assert new_ttl > old_ttl
    assert new_ttl <= settings.session_ttl


@pytest.mark.integration
@pytest.mark.asyncio
async def test_add_session_cost_ignores_non_positive_cost(test_session):
    """成本小于或等于 0 时，不应创建成本记录。"""

    key = f"session_cost:{test_session}"

    await session_manager.add_session_cost(test_session, 0)
    assert await redis_client.exists(key) == 0

    await session_manager.add_session_cost(test_session, -0.001)
    assert await redis_client.exists(key) == 0


@pytest.mark.asyncio
async def test_get_session_cost_returns_accumulated_cost(test_session):
    """测试获取 Session 累计成本"""

    await session_manager.add_session_cost(test_session, 0.001)
    await session_manager.add_session_cost(test_session, 0.002)

    cost = await session_manager.get_session_cost(test_session)

    assert cost == pytest.approx(0.003)


@pytest.mark.asyncio
async def test_get_session_cost_returns_zero_when_missing(test_session):
    """测试没有成本记录时返回 0.0"""

    cost = await session_manager.get_session_cost(test_session)

    assert cost == 0.0
