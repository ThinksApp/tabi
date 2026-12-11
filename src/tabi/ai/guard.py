"""Seudonimización y control de cifras de la respuesta (docs/08 §3 y §4)."""

import re

PSEUDO_RE = re.compile(r"\bCLIENTE_\d{2,3}\b")
NUMBER_RE = re.compile(r"\d[\d.,]*\d|\d")


class Pseudonymizer:
    """Equivalencias solo en memoria y por llamada; nunca se envían ni se guardan."""

    def __init__(self):
        self._by_real: dict[str, str] = {}
        self._by_alias: dict[str, str] = {}

    def alias(self, real: str) -> str:
        if real not in self._by_real:
            a = f"CLIENTE_{len(self._by_real) + 1:02d}"
            self._by_real[real], self._by_alias[a] = a, real
        return self._by_real[real]

    @property
    def aliases(self) -> set[str]:
        return set(self._by_alias)

    def restore(self, text: str) -> str:
        return PSEUDO_RE.sub(lambda m: self._by_alias.get(m.group(0), m.group(0)), text)


def _readings(token: str) -> set[float]:
    """Valores posibles de un número escrito en formato chileno o internacional."""
    t = token.strip(".,")
    out = set()
    candidates = {
        t.replace(".", "").replace(",", "."),        # 12.250.000 / 12,5
        t.replace(",", ""),                          # 12,250,000 / 12.5
    }
    for c in candidates:
        try:
            out.add(float(c))
        except ValueError:
            pass
    return out


def allowed_numbers(facts) -> set[float]:
    """Todo número presente en los hechos (también dentro de textos como '31-60') y sus redondeos."""
    vals: set[float] = set()

    def walk(x):
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            v = float(x)
            vals.update({v, abs(v)} | {round(abs(v), d) for d in (0, 1, 2)})
        elif isinstance(x, str):
            for tok in NUMBER_RE.findall(PSEUDO_RE.sub("", x)):
                for v in _readings(tok):
                    vals.update({v} | {round(v, d) for d in (0, 1, 2)})
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
    walk(facts)
    return vals


def invented_numbers(text: str, allowed: set[float]) -> list[str]:
    """Números del texto que no existen en los hechos. `allowed` ya incluye los redondeos a 0, 1 y 2
    decimales, así que la comparación es exacta: no se acepta ninguna cifra "parecida"."""
    keys = {round(a, 6) for a in allowed}
    return [tok for tok in NUMBER_RE.findall(PSEUDO_RE.sub("", text))
            if not any(round(r, 6) in keys for r in _readings(tok))]


def unknown_pseudonyms(text: str, known: set[str]) -> set[str]:
    return set(PSEUDO_RE.findall(text)) - known
