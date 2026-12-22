from __future__ import annotations

from functools import lru_cache
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Tomato Live"
    env: str = "development"
    log_level: str = "INFO"
    port: int = 8000

    # Auth
    jwt_secret: str = "tomato-live-dev-secret-change-in-production-min-32-chars"
    jwt_algorithm: str = "HS256"
    jwt_expire_hours: int = 168

    # Database
    database_path: str = "./data/tomato_live.db"

    # Payments
    payment_webhook_secret: str = "whsec_aiopen_r2_test"
    payment_webhook_tolerance_seconds: int = 300

    # Eval hooks
    enable_eval_hooks: bool = True

    # Location & dispatch
    rider_offline_seconds: float = 60.0
    offer_ttl_seconds: float = 30.0
    dispatch_search_radii_km: str = "2,5,10,25,50"
    dispatch_workers: int = 4
    dispatch_poll_interval_seconds: float = 0.5
    offer_sweep_interval_seconds: float = 0.5
    dispatch_retry_delay_seconds: float = 1.5
    location_flush_interval_seconds: float = 2.0

    # Default coordinates (Bengaluru center) when omitted
    default_lat: float = 12.9716
    default_lng: float = 77.5946

    # Batching (Bonus)
    enable_batching: bool = True
    batch_max_pickup_distance_km: float = 1.5
    batch_max_bearing_diff_deg: float = 50.0
    batch_max_detour_km: float = 2.0

    # Rate limiting (Bonus)
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = 600
    rate_limit_location_per_minute: int = 1200

    # AI support
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # Optional Redis URL (for multi-node docs/extensions)
    redis_url: str = ""

    @property
    def search_radii_km(self) -> List[float]:
        values: List[float] = []
        for part in self.dispatch_search_radii_km.split(","):
            part = part.strip()
            if not part:
                continue
            values.append(float(part))
        return values or [2.0, 5.0, 10.0, 25.0, 50.0]


@lru_cache
def get_settings() -> Settings:
    return Settings()
