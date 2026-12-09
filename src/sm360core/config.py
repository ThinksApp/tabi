"""Configuración de SM360 Core desde variables de entorno (prefijo SM360_)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SM360_", extra="ignore")

    # Dos roles distintos: la ingesta escribe, la Metrics API solo lee (ADR-010).
    ingest_database_url: str
    reader_database_url: str
    max_batch_rows: int = 20000


@lru_cache
def get_settings() -> Settings:
    return Settings()
