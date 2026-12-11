"""Proveedor de LLM detrás de una interfaz (ADR-007). Sin SDK: HTTPS directo a la Responses API.

Garantías: sin herramientas, salida con esquema estricto (`text.format` json_schema, strict) y
`store: false` (OpenAI no guarda el estado de la respuesta). Precios verificados el 2026-12-11 en
https://developers.openai.com/api/docs/pricing (USD por millón de tokens, nivel estándar).
"""

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol

PRICES_USD_PER_MTOK = {           # modelo: (entrada, salida)
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
}


class ProviderError(Exception):
    pass


@dataclass
class Completion:
    data: dict
    tokens_in: int
    tokens_out: int
    latency_ms: int


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(self, system: str, user: str, schema_name: str, schema: dict, max_output_tokens: int) -> Completion:
        ...


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    p_in, p_out = PRICES_USD_PER_MTOK[model]
    return round((tokens_in * p_in + tokens_out * p_out) / 1_000_000, 6)


class OpenAIProvider:
    name = "openai"

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com", timeout: float = 60):
        if model not in PRICES_USD_PER_MTOK:
            raise ValueError(f"modelo sin precio registrado: {model}")
        self._key, self.model, self._url, self._timeout = api_key, model, base_url.rstrip("/"), timeout

    def complete(self, system: str, user: str, schema_name: str, schema: dict, max_output_tokens: int) -> Completion:
        body = {
            "model": self.model,
            "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "text": {"format": {"type": "json_schema", "name": schema_name, "schema": schema, "strict": True}},
            "max_output_tokens": max_output_tokens,
            "store": False,
        }
        req = urllib.request.Request(f"{self._url}/v1/responses", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self._key}",
                                              "Content-Type": "application/json"})
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                out = json.load(resp)
        except urllib.error.HTTPError as exc:            # nunca se registra el cuerpo enviado
            raise ProviderError(f"HTTP {exc.code}") from None
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(type(exc).__name__) from None
        latency = int((time.monotonic() - t0) * 1000)
        usage = out.get("usage") or {}
        text_out = out.get("output_text")
        if text_out is None:
            parts = [c.get("text", "") for item in out.get("output", []) if item.get("type") == "message"
                     for c in item.get("content", []) if c.get("type") == "output_text"]
            text_out = "".join(parts)
        try:
            data = json.loads(text_out)
        except (TypeError, ValueError):
            raise ProviderError("respuesta sin JSON válido") from None
        return Completion(data, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)), latency)
