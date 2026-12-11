"""Configuración desde variables de entorno (nunca desde archivos versionados)."""

from functools import lru_cache

from pydantic import AliasChoices, Field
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
    # Empresas que el worker mantiene (p. ej. marcar acciones vencidas) aunque no tengan agente programado.
    # Lista separada por comas. Se suma a las empresas de TABI_SM360_TOKENS.
    tenants: str = ""
    # Clave maestra Fernet que cifra los secretos de integración en la base (solo api y tabi-admin).
    secrets_key: str = ""
    # URL pública para enlaces en las acciones (finding_explain_url).
    public_base_url: str = "https://tabi.thinksapp.cl"
    # El feed de acciones omite cambios de los últimos N segundos (transacciones aún sin confirmar).
    feed_lag_seconds: int = 60
    # Pasarela de IA (docs/08): apagada por defecto. La llave de OpenAI solo la tiene el worker.
    ai_enabled: str = "off"
    ai_model: str = "gpt-6.1-terra"
    openai_api_key: str = Field(default="", validation_alias=AliasChoices("OPENAI_API_KEY", "TABI_OPENAI_API_KEY"))
    openai_base_url: str = "https://api.openai.com"

    def sm360_token_map(self) -> dict[str, str]:
        out = {}
        for pair in filter(None, (x.strip() for x in self.sm360_tokens.split(","))):
            tenant, _, token = pair.partition("=")
            if tenant.strip() and token.strip():
                out[tenant.strip()] = token.strip()
        return out

    def tenant_list(self) -> list[str]:
        extra = {x.strip() for x in self.tenants.split(",") if x.strip()}
        return sorted(extra | set(self.sm360_token_map()))

    @property
    def ai_on(self) -> bool:
        return self.ai_enabled.strip().lower() in {"on", "1", "true", "si", "sí"} and bool(self.openai_api_key)

    @property
    def kill_switch_on(self) -> bool:
        return self.kill_switch.strip().lower() in {"on", "1", "true", "si", "sí"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
