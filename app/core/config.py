from pydantic import AnyUrl
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )

    deepseek_api_key: str
    deepseek_base_url: AnyUrl = "https://api.deepseek.com"
    deepseek_model: str
    redis_url: str = "redis://redis:6379/0"
    session_ttl: int = 86400
    llm_cache_hit_price_off_peak: float = 0.02
    llm_cache_hit_price_peak: float = 0.04

    llm_cache_miss_price_off_peak: float = 1.00
    llm_cache_miss_price_peak: float = 2.00

    llm_output_price_off_peak: float = 4.00
    llm_output_price_peak: float = 8.00

    llm_request_timeout: float = 30.0
    llm_max_retries: int = 2
    llm_retry_base_delay: float = 0.5
    llm_retry_max_delay: float = 2.0

    # Redis 用户级限流
    rate_limit_enabled: bool = True
    rate_limit_requests: int = 20
    rate_limit_window: int = 60

    llm_max_concurrency: int = 10
    llm_concurrency_wait_timeout: float = 10.0
    # Redis 全局并发控制
    llm_global_max_concurrency: int = 10
    llm_global_lease_ttl: int = 60
    llm_global_lease_renew_interval: float = 20.0
    llm_global_poll_interval: float = 0.1
    llm_global_redis_operation_timeout: float = 2.0
    system_prompt: str = "你是一名资深云计算和 Kubernetes 架构师，" "请使用中文回答。"


settings = Settings()
