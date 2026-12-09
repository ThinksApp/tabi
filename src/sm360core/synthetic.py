"""Generador de datos sintéticos de cobranza (ADR-007).

Determinístico: la misma semilla y fecha producen exactamente los mismos datos.
Nombres y códigos inventados; no se usa ni se imita ningún dato real (sin RUT).
Simula día a día la cartera y produce las fotos diarias, de modo que las métricas
históricas (comportamiento de pago, verificación) funcionan desde el primer día.

Casos plantados (el Agente de Cobranzas DEBE detectarlos; sirven de prueba de aceptación):
  C-PL01  Deterioro: pagaba a tiempo en la ventana anterior y ahora paga ~35 días tarde.
  C-PL02  Deuda crítica: factura grande con más de 90 días de atraso.
  C-PL03  Pago reciente: factura atrasada pagada 2 días antes de la fecha de corte.
  C-PL04  Sobre el límite de crédito: deuda abierta mayor que su línea.
  C-PL05  Buen pagador (control): nunca se atrasa; NO debe generar hallazgos.
"""

import random
from dataclasses import dataclass, field
from datetime import date, timedelta

from sm360core.rules import bucket_for

_PREFIX = ["Comercial", "Distribuidora", "Inversiones", "Servicios", "Importadora", "Constructora", "Agrícola"]
_CORE = ["Andalué", "Puelche", "Quillay", "Ñirre", "Coigüe", "Calafate", "Tepú", "Luma", "Maqui", "Boldo",
         "Litre", "Peumo", "Raulí", "Ulmo", "Lenga", "Tineo", "Patagua", "Chequén", "Arrayán", "Corcolén"]
_SUFFIX = ["SpA", "Ltda.", "S.A."]
_SELLERS = ["Vendedor Norte", "Vendedor Centro", "Vendedor Sur"]

PLANTED = {
    "C-PL01": "Deterioro del comportamiento de pago",
    "C-PL02": "Deuda crítica de más de 90 días",
    "C-PL03": "Factura atrasada pagada recientemente",
    "C-PL04": "Deuda sobre el límite de crédito",
    "C-PL05": "Buen pagador (control negativo)",
}


@dataclass
class SyntheticData:
    as_of: date
    start: date
    customers: list[dict] = field(default_factory=list)
    documents: list[dict] = field(default_factory=list)
    snapshots: list[dict] = field(default_factory=list)
    paid_dates: dict[int, date] = field(default_factory=dict)


def _amount(rng: random.Random, low: int, high: int) -> float:
    return float(rng.randrange(low, high, 10_000))


def generate(as_of: date, days: int = 180, n_customers: int = 40, seed: int = 42) -> SyntheticData:
    rng = random.Random(seed)
    start = as_of - timedelta(days=days)
    data = SyntheticData(as_of=as_of, start=start)
    docs: list[tuple[dict, date | None]] = []  # (documento, fecha de pago o None si sigue abierto)
    next_entry = [1000]

    def add_invoice(code: str, doc_date: date, amount: float, pay_delay: int | None, terms: int = 30) -> None:
        next_entry[0] += 1
        due = doc_date + timedelta(days=terms)
        paid = due + timedelta(days=pay_delay) if pay_delay is not None else None
        docs.append(({"doc_entry": next_entry[0], "doc_type": "INVOICE", "doc_num": next_entry[0] + 50_000,
                      "customer_code": code, "doc_date": doc_date, "due_date": due,
                      "total_amount": amount, "canceled": False}, paid))

    def add_customer(code: str, credit_limit: float, terms: int = 30) -> None:
        name = f"{rng.choice(_PREFIX)} {rng.choice(_CORE)} {rng.choice(_SUFFIX)}"
        data.customers.append({"customer_code": code, "customer_name": name, "tax_id": None,
                               "is_natural_person": False, "credit_limit": credit_limit,
                               "payment_terms_days": terms, "sales_person": rng.choice(_SELLERS)})

    # --- Cartera general: perfiles al azar ---
    for i in range(1, n_customers + 1):
        code = f"C-{i:03d}"
        add_customer(code, _amount(rng, 5_000_000, 40_000_000))
        profile = rng.choices(["puntual", "tardio", "moroso"], weights=[6, 3, 1])[0]
        d = start + timedelta(days=rng.randrange(0, 20))
        while d <= as_of:
            delay = {"puntual": rng.randint(-5, 3), "tardio": rng.randint(5, 25),
                     "moroso": rng.choice([rng.randint(20, 60), None])}[profile]
            add_invoice(code, d, _amount(rng, 300_000, 4_000_000), delay)
            d += timedelta(days=rng.randrange(12, 35))

    # --- Casos plantados ---
    add_customer("C-PL01", 30_000_000)
    for k in range(0, days, 15):  # pagaba a tiempo antes; en los últimos 90 días, ~35 días tarde
        doc_date = start + timedelta(days=k)
        due = doc_date + timedelta(days=30)
        late = (as_of - due).days < 120
        add_invoice("C-PL01", doc_date, 2_000_000.0, 35 if late else 0)

    add_customer("C-PL02", 50_000_000)
    add_invoice("C-PL02", as_of - timedelta(days=150), 18_500_000.0, None)  # 120 días vencida
    add_invoice("C-PL02", as_of - timedelta(days=20), 1_200_000.0, None)

    add_customer("C-PL03", 20_000_000)
    pl03_doc = as_of - timedelta(days=75)  # vence a los 30: 45 días de atraso al pagarse
    add_invoice("C-PL03", pl03_doc, 3_400_000.0, (as_of - timedelta(days=2) - (pl03_doc + timedelta(days=30))).days)

    add_customer("C-PL04", 5_000_000)
    for k in (10, 25, 40):
        add_invoice("C-PL04", as_of - timedelta(days=k), 2_500_000.0, None)  # 7,5 MM abiertos > 5 MM

    add_customer("C-PL05", 20_000_000)
    for k in range(0, days, 20):
        add_invoice("C-PL05", start + timedelta(days=k), 1_500_000.0, -2)

    # --- Estado final de documentos y fotos diarias ---
    for doc, paid in docs:
        is_paid = paid is not None and paid <= as_of
        data.documents.append({**doc, "paid_to_date": doc["total_amount"] if is_paid else 0.0})
        if is_paid:
            data.paid_dates[doc["doc_entry"]] = paid
        last_open = min(paid - timedelta(days=1), as_of) if paid is not None else as_of
        day = max(doc["doc_date"], start)
        while day <= last_open:
            overdue = (day - doc["due_date"]).days
            data.snapshots.append({"snapshot_date": day, "doc_type": doc["doc_type"], "doc_entry": doc["doc_entry"],
                                   "customer_code": doc["customer_code"], "due_date": doc["due_date"],
                                   "open_amount": doc["total_amount"], "days_overdue": overdue,
                                   "bucket": bucket_for(overdue)})
            day += timedelta(days=1)
    return data


def load(conn, data: SyntheticData) -> dict:
    """Carga los datos en el tenant de la transacción (tenant_transaction con el rol de ingesta).

    Idempotente: volver a cargar la misma semilla y fecha no duplica nada.
    """
    from datetime import datetime, time, timezone

    from sm360core import ingest

    run_id = ingest.start_sync_run(conn, "SYNTHETIC", "ar_documents")
    ingest.upsert_customers(conn, data.customers)
    ingest.upsert_documents(conn, data.documents, run_id)
    for i in range(0, len(data.snapshots), 5000):
        ingest.insert_snapshot_rows(conn, data.snapshots[i:i + 5000])
    ingest.finish_sync_run(conn, run_id, len(data.customers) + len(data.documents),
                           finished_at=datetime.combine(data.as_of, time(6, 0), tzinfo=timezone.utc),
                           watermark=data.as_of.isoformat())
    return {"customers": len(data.customers), "documents": len(data.documents),
            "snapshot_rows": len(data.snapshots), "sync_run_id": run_id}
