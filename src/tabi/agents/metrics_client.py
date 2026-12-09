"""Cliente de la Metrics API de SM360 (contracts/sm360-metrics-api.v1.yaml).

TABI no importa sm360core (ADR-010): solo habla HTTP con el contrato. El transporte es
inyectable para pruebas. Ningún dato de esta API se modifica: es solo lectura.
"""

import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date

Fetch = Callable[[str, dict], dict]


class MetricsUnavailable(Exception):
    pass


def http_fetch(base_url: str, token: str, timeout: float = 30) -> Fetch:
    def fetch(path: str, params: dict) -> dict:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        req = urllib.request.Request(f"{base_url.rstrip('/')}{path}?{query}",
                                     headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except Exception as exc:  # red, 401, 5xx: el motor lo registra como fallo de la ejecución
            raise MetricsUnavailable(f"{path}: {type(exc).__name__}") from None
    return fetch


class MetricsClient:
    def __init__(self, fetch: Fetch):
        self._fetch = fetch

    def freshness(self) -> dict:
        return self._fetch("/v1/collections/freshness", {})

    def open_items(self, as_of: date, overdue_only: bool = False) -> dict:
        """Recorre todas las páginas; devuelve totales e ítems completos."""
        first = self._fetch("/v1/collections/open-items",
                            {"as_of": as_of.isoformat(), "overdue_only": str(overdue_only).lower()})
        items, cursor = list(first["items"]), first.get("next_cursor")
        while cursor:
            page = self._fetch("/v1/collections/open-items", {"as_of": as_of.isoformat(), "cursor": cursor,
                                                              "overdue_only": str(overdue_only).lower()})
            items += page["items"]
            cursor = page.get("next_cursor")
        return {**first, "items": items, "next_cursor": None}

    def payment_behavior(self, as_of: date, window_days: int) -> dict:
        return self._fetch("/v1/collections/payment-behavior",
                           {"as_of": as_of.isoformat(), "window_days": window_days})
