from prometheus_client import Counter, Gauge, Histogram, generate_latest
from prometheus_client import CONTENT_TYPE_LATEST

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
)


def get_metrics() -> tuple[bytes, str]:
    """生成 Prometheus 格式的监控指标。"""
    return generate_latest(), CONTENT_TYPE_LATEST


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
