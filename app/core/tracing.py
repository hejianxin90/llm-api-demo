import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
    OTLPSpanExporter,
)
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

tracer_provider: TracerProvider | None = None
redis_instrumentor: RedisInstrumentor | None = None


def setup_tracing() -> None:
    """初始化 OpenTelemetry Tracing。

    Kubernetes 环境默认启用 OTLP 导出；
    本地环境默认关闭网络导出，避免测试时连接不可用的 Collector。

    可通过 OTEL_TRACES_EXPORTER 显式控制：
    - otlp：启用 OTLP 导出
    - none：关闭 Span 导出
    """
    global tracer_provider, redis_instrumentor

    if tracer_provider is not None:
        return

    resource = Resource.create(
        {
            "service.name": os.getenv("OTEL_SERVICE_NAME", "llm-api"),
            "service.version": "2.1.0",
        }
    )

    provider = TracerProvider(resource=resource)

    # 优先读取显式配置；未配置时根据运行环境决定。
    default_exporter = "otlp" if os.getenv("KUBERNETES_SERVICE_HOST") else "none"
    exporter_mode = (
        os.getenv(
            "OTEL_TRACES_EXPORTER",
            default_exporter,
        )
        .strip()
        .lower()
    )

    if exporter_mode == "otlp":
        exporter = OTLPSpanExporter()
        provider.add_span_processor(BatchSpanProcessor(exporter))
    elif exporter_mode != "none":
        raise ValueError(
            "Unsupported OTEL_TRACES_EXPORTER value: "
            f"{exporter_mode!r}. Supported values: 'otlp', 'none'."
        )

    trace.set_tracer_provider(provider)

    tracer_provider = provider

    # 自动采集 Redis 命令的调用信息
    redis_instrumentor = RedisInstrumentor()
    redis_instrumentor.instrument(
        tracer_provider=provider,
    )


def instrument_fastapi(app) -> None:
    """为 FastAPI 应用启用自动埋点。"""
    if tracer_provider is None:
        raise RuntimeError("Tracing has not been initialized")

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=tracer_provider,
    )


def shutdown_tracing() -> None:
    """关闭 Tracing 并尽可能导出剩余 Span。"""
    global tracer_provider, redis_instrumentor

    if redis_instrumentor is not None:
        redis_instrumentor.uninstrument()
        redis_instrumentor = None

    if tracer_provider is not None:
        tracer_provider.shutdown()
        tracer_provider = None
