"""Runtime settings, read from the environment (prefix VINYL_) or a .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VINYL_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://vinyl:vinyl@localhost:5432/vinyl"
    data_dir: Path = Path("data")  # uploads and crops; a volume in Compose

    # The VLM server runs natively on the Mac Studio (HANDOFF.md §7). From inside a
    # container the host is reached as host.docker.internal; see docker-compose.yml.
    vlm_backend: Literal["mlx", "ollama", "hosted"] = "mlx"
    vlm_base_url: str = "http://127.0.0.1:8080"
    vlm_model: str = "mlx-community/Qwen2.5-VL-7B-Instruct-4bit"
    vlm_timeout_s: float = 120.0
    vlm_api_key: SecretStr | None = None  # only for HostedTranscriber

    # Discogs requires a unique User-Agent on every request (HANDOFF.md §4).
    discogs_user_agent: str = "VinylCatalog/0.1 (+https://github.com/lilaland/vinyl)"
    # The app's OAuth 1.0a consumer credentials (register at discogs.com/settings/developers).
    discogs_consumer_key: SecretStr | None = None
    discogs_consumer_secret: SecretStr | None = None
    discogs_oauth_callback_url: str = "http://localhost:8000/discogs/callback"

    # Key for encrypting Discogs OAuth tokens at rest. Lives here, never in the database.
    token_encryption_key: SecretStr | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
