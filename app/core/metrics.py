import os
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)
from prometheus_client import CONTENT_TYPE_LATEST


def get_metrics() -> tuple[bytes, str]:
    """生成 Prometheus 格式的监控指标，支持多进程汇总。"""

    multiprocess_dir = os.getenv("PROMETHEUS_MULTIPROC_DIR")

    if multiprocess_dir:
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return generate_latest(registry), CONTENT_TYPE_LATEST

    # 本地开发和单进程测试继续使用默认 registry
    return generate_latest(), CONTENT_TYPE_LATEST


# HTTP 请求总数
HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total number of HTTP requests",
    ["method", "endpoint", "status_code"],
)

# HTTP 请求耗时
HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "endpoint"],
)

# 当前正在处理的 HTTP 请求数
HTTP_REQUESTS_IN_PROGRESS = Gauge(
    "http_requests_in_progress",
    "Number of HTTP requests currently being processed",
    ["method", "endpoint"],
    multiprocess_mode="livesum",
)


# LLM 模型调用总数
LLM_REQUESTS_TOTAL = Counter(
    "llm_requests_total",
    "Total number of LLM requests",
    ["method"],
)

# LLM 模型调用耗时
LLM_REQUEST_DURATION = Histogram(
    "llm_request_duration_seconds",
    "LLM request duration in seconds",
    ["method"],
)

# LLM 模型调用失败次数
LLM_ERRORS_TOTAL = Counter(
    "llm_errors_total",
    "Total number of failed LLM requests",
    ["method"],
)

# LLM Token 消耗
LLM_TOKENS_TOTAL = Counter(
    "llm_tokens_total",
    "Total number of LLM tokens consumed",
    ["direction"],
)

LLM_CACHE_TOKENS_TOTAL = Counter(
    "llm_cache_tokens_total",
    "Total number of cached and uncached input tokens",
    ["cache_type"],
)
LLM_COST_TOTAL = Counter(
    "llm_cost_total",
    "Total cost of LLM requests",
    ["cost_type", "currency", "model"],
)


LLM_REQUEST_RETRIES = Counter(
    "llm_request_retries_total",
    "Total number of LLM request retries",
    ["model"],
)

LLM_REQUEST_TIMEOUTS = Counter(
    "llm_request_timeouts_total",
    "Total number of LLM request timeouts",
    ["model"],
)

LLM_REQUEST_FAILURES = Counter(
    "llm_request_failures_total",
    "Total number of LLM requests that failed after retry handling",
    ["model"],
)

# Redis 限流拒绝次数
RATE_LIMIT_REJECTIONS = Counter(
    "rate_limit_rejections_total",
    "Total number of requests rejected by rate limiting",
    ["endpoint"],
)

# Redis 限流后端异常次数
RATE_LIMIT_BACKEND_ERRORS = Counter(
    "rate_limit_backend_errors_total",
    "Total number of rate limiting backend errors",
    ["endpoint"],
)

# 当前占用的 LLM 并发槽位数
LLM_CONCURRENCY_IN_PROGRESS = Gauge(
    "llm_concurrency_in_progress",
    "Number of LLM requests currently holding concurrency slots",
    multiprocess_mode="livesum",
)

# LLM 并发等待超时次数
LLM_CONCURRENCY_WAIT_TIMEOUTS = Counter(
    "llm_concurrency_wait_timeouts_total",
    "Total number of LLM requests that timed out waiting for concurrency slots",
)
# Redis 全局并发控制
LLM_GLOBAL_CONCURRENCY_IN_PROGRESS = Gauge(
    "llm_global_concurrency_in_progress",
    "Number of LLM requests holding Redis global concurrency leases",
    multiprocess_mode="livesum",
)

LLM_GLOBAL_CONCURRENCY_WAIT_TIMEOUTS = Counter(
    "llm_global_concurrency_wait_timeouts_total",
    "Number of LLM requests that timed out waiting for Redis global leases",
)

LLM_GLOBAL_CONCURRENCY_LEASE_LOSSES = Counter(
    "llm_global_concurrency_lease_losses_total",
    "Number of LLM requests that lost their Redis global concurrency leases",
)

LLM_GLOBAL_CONCURRENCY_BACKEND_ERRORS = Counter(
    "llm_global_concurrency_backend_errors_total",
    "Number of Redis errors during global concurrency control",
)
