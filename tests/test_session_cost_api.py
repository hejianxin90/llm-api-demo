import pytest

from unittest.mock import AsyncMock
from httpx import ASGITransport, AsyncClient

from api import app, session_manager


@pytest.fixture
async def api_client():
    """创建异步 API 测试客户端"""

    transport = ASGITransport(app=app)

    async with AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        yield client


@pytest.mark.asyncio
async def test_get_session_cost_success(
    api_client,
    monkeypatch,
):
    """测试 Session 存在且有成本"""

    session_id = "test-session-cost-001"

    monkeypatch.setattr(
        session_manager,
        "get_messages",
        AsyncMock(return_value=[]),
    )

    monkeypatch.setattr(
        session_manager,
        "get_session_cost",
        AsyncMock(return_value=0.001177),
    )

    response = await api_client.get(f"/sessions/{session_id}/cost")

    assert response.status_code == 200

    data = response.json()

    assert data["session_id"] == session_id
    assert data["cost"] == pytest.approx(0.001177)
    assert data["currency"] == "CNY"


@pytest.mark.asyncio
async def test_get_session_cost_returns_zero(
    api_client,
    monkeypatch,
):
    """测试 Session 存在但没有成本记录"""

    session_id = "test-session-cost-002"

    monkeypatch.setattr(
        session_manager,
        "get_messages",
        AsyncMock(return_value=[]),
    )

    monkeypatch.setattr(
        session_manager,
        "get_session_cost",
        AsyncMock(return_value=0.0),
    )

    response = await api_client.get(f"/sessions/{session_id}/cost")

    assert response.status_code == 200

    data = response.json()

    assert data["session_id"] == session_id
    assert data["cost"] == 0.0
    assert data["currency"] == "CNY"


@pytest.mark.asyncio
async def test_get_session_cost_session_not_found(
    api_client,
    monkeypatch,
):
    """测试 Session 不存在"""

    session_id = "test-session-cost-003"

    monkeypatch.setattr(
        session_manager,
        "get_messages",
        AsyncMock(side_effect=ValueError("会话不存在")),
    )

    get_cost_mock = AsyncMock(return_value=0.0)

    monkeypatch.setattr(
        session_manager,
        "get_session_cost",
        get_cost_mock,
    )

    response = await api_client.get(f"/sessions/{session_id}/cost")

    assert response.status_code == 404
    assert response.json()["detail"] == "会话不存在"

    # Session 不存在时，不应该继续读取成本
    get_cost_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_session_cost_session_expired(
    api_client,
    monkeypatch,
):
    """测试 Session 已过期"""

    session_id = "test-session-cost-004"

    monkeypatch.setattr(
        session_manager,
        "get_messages",
        AsyncMock(side_effect=ValueError("会话不存在或已过期")),
    )

    get_cost_mock = AsyncMock(return_value=0.0)

    monkeypatch.setattr(
        session_manager,
        "get_session_cost",
        get_cost_mock,
    )

    response = await api_client.get(f"/sessions/{session_id}/cost")

    assert response.status_code == 404

    get_cost_mock.assert_not_awaited()
