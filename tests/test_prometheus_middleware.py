
import pytest

from api import PrometheusMiddleware
from app.core.metrics import (
    HTTP_REQUESTS_TOTAL,
    HTTP_REQUEST_DURATION,
    HTTP_REQUESTS_IN_PROGRESS,
)


@pytest.mark.asyncio
async def test_prometheus_middleware_records_request():
    """验证中间件正确记录 HTTP 请求指标。"""

    async def fake_app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [],
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": b"ok",
                "more_body": False,
            }
        )

    middleware = PrometheusMiddleware(fake_app)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/metrics-test",
        "route": type(
            "Route",
            (),
            {"path": "/metrics-test"},
        )(),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    counter = HTTP_REQUESTS_TOTAL.labels(
        method="GET",
        endpoint="/metrics-test",
        status_code="200",
    )

    histogram = HTTP_REQUEST_DURATION.labels(
        method="GET",
        endpoint="/metrics-test",
    )

    gauge = HTTP_REQUESTS_IN_PROGRESS.labels(
        method="GET",
        endpoint="/metrics-test",
    )

    before_counter = counter._value.get()
    def get_histogram_count():
        for metric in HTTP_REQUEST_DURATION.collect():
            for sample in metric.samples:
                if (
                    sample.name == "http_request_duration_seconds_count"
                    and sample.labels.get("method") == "GET"
                    and sample.labels.get("endpoint") == "/metrics-test"
                ):
                    return sample.value
        return 0


    before_count = get_histogram_count()

    await middleware(scope, receive, send)

    assert counter._value.get() == before_counter + 1
    assert get_histogram_count() == before_count + 1
    assert gauge._value.get() == 0


@pytest.mark.asyncio
async def test_prometheus_middleware_skips_metrics_endpoint():
    """验证 /metrics 请求不会被统计。"""

    called = False

    async def fake_app(scope, receive, send):
        nonlocal called
        called = True

    middleware = PrometheusMiddleware(fake_app)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/metrics",
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    await middleware(scope, receive, send)

    assert called is True


@pytest.mark.asyncio
async def test_prometheus_middleware_skips_non_http_scope():
    """验证非 HTTP 请求直接交给下游应用。"""

    called = False

    async def fake_app(scope, receive, send):
        nonlocal called
        called = True

    middleware = PrometheusMiddleware(fake_app)

    scope = {
        "type": "websocket",
        "path": "/ws",
    }

    async def receive():
        return {"type": "websocket.disconnect"}

    async def send(message):
        pass

    await middleware(scope, receive, send)

    assert called is True


from fastapi.testclient import TestClient

from api import app
from app.core.metrics import get_metrics


def test_get_metrics():
    """验证 Prometheus 指标生成函数。"""

    data, content_type = get_metrics()

    assert isinstance(data, bytes)
    assert "text/plain" in content_type


def test_metrics_endpoint():
    """验证 /metrics 接口正常返回 Prometheus 指标。"""

    client = TestClient(app)

    response = client.get("/metrics")

    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert "python_gc_objects_collected_total" in response.text
