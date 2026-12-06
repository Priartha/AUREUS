from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    delta_base_url: str = "https://api.india.delta.exchange"
    delta_symbol: str = "BTCUSD"

    analysis_cache_seconds: int = 5
    request_timeout_seconds: float = 12.0


settings = Settings()
