
from unittest.mock import Mock

import pytest

from app.core import tracing


class FakeTracerProvider:
    def __init__(self, resource=None):
        self.resource = resource
        self.processors = []
        self.shutdown_called = False

    def add_span_processor(self, processor):
        self.processors.append(processor)

    def shutdown(self):
        self.shutdown_called = True


class FakeRedisInstrumentor:
    def __init__(self):
        self.instrument_called = False
        self.uninstrument_called = False
        self.tracer_provider = None

    def instrument(self, tracer_provider=None):
        self.instrument_called = True
        self.tracer_provider = tracer_provider

    def uninstrument(self):
        self.uninstrument_called = True


@pytest.fixture
def isolated_tracing(monkeypatch):
    """隔离 Tracing 全局状态，避免影响其他测试。"""
    monkeypatch.setattr(tracing, "tracer_provider", None)
    monkeypatch.setattr(tracing, "redis_instrumentor", None)

    provider = FakeTracerProvider()
    redis_instrumentor = FakeRedisInstrumentor()

    monkeypatch.setattr(
        tracing,
        "TracerProvider",
        lambda resource=None: provider,
    )
    monkeypatch.setattr(
        tracing,
        "RedisInstrumentor",
        lambda: redis_instrumentor,
    )

    set_provider = Mock()
    monkeypatch.setattr(
        tracing.trace,
        "set_tracer_provider",
        set_provider,
    )

    return provider, redis_instrumentor, set_provider


def test_setup_tracing_returns_when_already_initialized(
    monkeypatch,
):
    """Tracing 已初始化时，重复调用不应重新创建 Provider。"""
    existing_provider = FakeTracerProvider()
    existing_instrumentor = FakeRedisInstrumentor()

    monkeypatch.setattr(
        tracing,
        "tracer_provider",
        existing_provider,
    )
    monkeypatch.setattr(
        tracing,
        "redis_instrumentor",
        existing_instrumentor,
    )

    provider_factory = Mock()
    monkeypatch.setattr(
        tracing,
        "TracerProvider",
        provider_factory,
    )

    tracing.setup_tracing()

    provider_factory.assert_not_called()
    assert tracing.tracer_provider is existing_provider
    assert tracing.redis_instrumentor is existing_instrumentor


def test_setup_tracing_enables_otlp_exporter(
    monkeypatch,
    isolated_tracing,
):
    """OTLP 配置应创建 Exporter 和 BatchSpanProcessor。"""
    provider, redis_instrumentor, set_provider = isolated_tracing

    exporter = Mock()
    processor = Mock()

    exporter_factory = Mock(return_value=exporter)
    processor_factory = Mock(return_value=processor)

    monkeypatch.setattr(
        tracing,
        "OTLPSpanExporter",
        exporter_factory,
    )
    monkeypatch.setattr(
        tracing,
        "BatchSpanProcessor",
        processor_factory,
    )
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)

    tracing.setup_tracing()

    exporter_factory.assert_called_once_with()
    processor_factory.assert_called_once_with(exporter)
    assert provider.processors == [processor]
    assert tracing.tracer_provider is provider
    assert redis_instrumentor.instrument_called
    assert redis_instrumentor.tracer_provider is provider
    set_provider.assert_called_once_with(provider)


def test_setup_tracing_rejects_unsupported_exporter(
    monkeypatch,
    isolated_tracing,
):
    """不支持的 Exporter 配置应明确报错。"""
    provider, redis_instrumentor, set_provider = isolated_tracing

    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "invalid")
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)

    with pytest.raises(
        ValueError,
        match="Unsupported OTEL_TRACES_EXPORTER value",
    ):
        tracing.setup_tracing()

    assert tracing.tracer_provider is None
    assert tracing.redis_instrumentor is None
    assert provider.processors == []
    assert not redis_instrumentor.instrument_called
    set_provider.assert_not_called()


def test_instrument_fastapi_requires_initialized_tracing(
    monkeypatch,
):
    """没有初始化 Tracing 时，不允许启用 FastAPI 自动埋点。"""
    monkeypatch.setattr(tracing, "tracer_provider", None)

    app = Mock()

    with pytest.raises(
        RuntimeError,
        match="Tracing has not been initialized",
    ):
        tracing.instrument_fastapi(app)


def test_instrument_fastapi_uses_initialized_provider(
    monkeypatch,
):
    """FastAPI 自动埋点应使用当前 TracerProvider。"""
    provider = FakeTracerProvider()
    app = Mock()
    instrument_app = Mock()

    monkeypatch.setattr(
        tracing,
        "tracer_provider",
        provider,
    )
    monkeypatch.setattr(
        tracing.FastAPIInstrumentor,
        "instrument_app",
        instrument_app,
    )

    tracing.instrument_fastapi(app)

    instrument_app.assert_called_once_with(
        app,
        tracer_provider=provider,
    )
