"""Configuración desde variables de entorno (nunca desde archivos versionados)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TABI_", extra="ignore")

    # Cada proceso se conecta con SU rol (runtime, api); nunca con tabi_owner.
    database_url: str
    kill_switch: str = "off"
    worker_poll_seconds: int = 60

    @property
    def kill_switch_on(self) -> bool:
        return self.kill_switch.strip().lower() in {"on", "1", "true", "si", "sí"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
