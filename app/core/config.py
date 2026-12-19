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
    system_prompt: str = (
        "你是一名资深云计算和 Kubernetes 架构师，"
        "请使用中文回答。"
    )


settings = Settings()
