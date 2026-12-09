"""Configuración desde variables de entorno (nunca desde archivos versionados)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TABI_", extra="ignore")

    # Cada proceso se conecta con SU rol (runtime, api); nunca con tabi_owner.
    database_url: str
    kill_switch: str = "off"
    worker_poll_seconds: int = 60
    # Metrics API de SM360 (red interna) y un token de servicio por empresa: "tenant=token,tenant2=token2".
    # Solo las empresas listadas aquí se ejecutan en forma programada.
    sm360_url: str = "http://sm360-core:8000"
    sm360_tokens: str = ""

    def sm360_token_map(self) -> dict[str, str]:
        out = {}
        for pair in filter(None, (x.strip() for x in self.sm360_tokens.split(","))):
            tenant, _, token = pair.partition("=")
            if tenant.strip() and token.strip():
                out[tenant.strip()] = token.strip()
        return out

    @property
    def kill_switch_on(self) -> bool:
        return self.kill_switch.strip().lower() in {"on", "1", "true", "si", "sí"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
