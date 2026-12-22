"""Configuration applicative centralisée (compatible .env et hors-ligne)."""

from functools import lru_cache
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Tekhnica AI Cockpit"
    app_env: str = "development"
    demo_mode: bool = True
    seed_demo_data: bool = True
    clean_start: bool = False

    secret_key: str = "dev-only-tekhnica-jwt-secret-key-change-in-production-2026"
    encryption_key: str = ""
    access_token_expire_minutes: int = 480
    cookie_name: str = "tekhnica_session"
    cookie_secure: bool = False

    database_url: str = "sqlite:///./data/tekhnica.db"

    cors_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://localhost:8080,https://localhost:8443"
    )

    qdrant_url: str = "http://qdrant:6333"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dimension: int = 1024
    embedding_endpoint: str = "http://litellm:4000/v1"

    litellm_url: str = "http://litellm:4000/v1"
    nas_root_path: str = "/mnt/nas"
    egress_offline_mode: bool = False
    ram_ceiling_pct: int = 78

    # Réseau & gestion dynamique des ressources (auto-détectés par nexus.py)
    active_port: int = 8000
    lan_ip: str = ""
    resource_policy_path: str = "./data/resource_policy.json"

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
