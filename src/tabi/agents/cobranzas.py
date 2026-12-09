"""Agente de Cobranzas v1.0.0: reglas determinísticas (docs/02 §6.1). Sin E/S ni IA.

Entradas: respuestas de la Metrics API. Salida: candidatos a hallazgo y la acción
propuesta para cada uno. Todas las cifras salen de los datos; nada se inventa.

Precisiones sobre el documento de arquitectura (registradas en el checkpoint):
- COB-R2 exige además que el atraso actual sea positivo y que suba al menos
  `min_increase_days`; sin esto, un buen pagador con atraso negativo (paga antes)
  cumpliría "actual >= 1,5 × anterior".
- Factor de deterioro (prioridad) = (atraso actual − máx(atraso anterior, 0)) / 30, acotado a [0, 1].
- Criticidad de COB-R1 = el peor tramo entre sus documentos vencidos.
"""

from collections import defaultdict
from dataclasses import dataclass, field

AGENT_CODE = "COLLECTIONS"
AGENT_VERSION = "1.0.0"
SEVERITY_BY_BUCKET = {"1-30": "LOW", "31-60": "MEDIUM", "61-90": "HIGH", ">90": "CRITICAL"}
SEVERITY_ORDER = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
BUCKET_ORDER = ["1-30", "31-60", "61-90", ">90"]


@dataclass
class Candidate:
    rule_id: str
    entity_type: str
    entity_id: str
    indicator: str
    severity: str
    priority_score: float
    observed_value: float | None
    expected_value: float | None
    impact_potential: float | None
    impact_estimated: float | None
    impact_method: str
    resolution_criteria: dict
    payload: dict
    evidence: list[dict] = field(default_factory=list)  # {evidence_id, source, reference, values}


def merge_params(defaults: dict, overrides: dict | None) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in defaults.items()}
    for k, v in (overrides or {}).items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def clp(amount: float) -> str:
    return "$" + f"{round(amount):,}".replace(",", ".")


def evaluate(params: dict, freshness: dict, open_now: dict, open_before: dict | None, behavior: dict) -> list[Candidate]:
    """COB-D primero: si los datos no son confiables, no se evalúan reglas de negocio."""
    if freshness.get("status") != "OK":
        return [_cob_d(freshness)]
    behavior_by_customer = {b["customer_code"]: b for b in behavior.get("items", [])}
    return (_cob_r1(params, open_now, behavior_by_customer)
            + _cob_r2(params, behavior_by_customer, open_now)
            + _cob_r3(params, open_now, open_before))


def _cob_d(freshness: dict) -> Candidate:
    return Candidate(
        rule_id="COB-D", entity_type="DATA_SOURCE", entity_id="sm360", indicator="frescura_datos",
        severity="HIGH", priority_score=0.0, observed_value=None, expected_value=None,
        impact_potential=None, impact_estimated=None, impact_method="no aplica (técnico)",
        resolution_criteria={"type": "freshness_ok"},
        payload={"freshness": freshness},
        evidence=[{"evidence_id": "freshness", "source": "sm360.freshness", "reference": "freshness",
                   "values": freshness}])


def _deterioration(b: dict | None) -> float:
    if not b or b.get("avg_days_late_current_window") is None or b.get("avg_days_late_previous_window") is None:
        return 0.0
    delta = b["avg_days_late_current_window"] - max(b["avg_days_late_previous_window"], 0)
    return min(max(delta / 30, 0.0), 1.0)


def _cob_r1(params: dict, open_now: dict, behavior: dict) -> list[Candidate]:
    p = params["COB-R1"]
    weights, rates = params["bucket_weights"], params["recovery_rates"]
    overdue = [i for i in open_now["items"] if i["days_overdue"] > 0]
    total_overdue = sum(i["open_amount"] for i in overdue)
    threshold = max(p["min_share_of_overdue"] * total_overdue, p["min_amount"])
    by_customer: dict[str, list[dict]] = defaultdict(list)
    for item in overdue:
        by_customer[item["customer_code"]].append(item)

    out = []
    for code, docs in sorted(by_customer.items()):
        amount = sum(d["open_amount"] for d in docs)
        if amount < threshold:
            continue
        worst = max((d["bucket"] for d in docs), key=BUCKET_ORDER.index)
        det = _deterioration(behavior.get(code))
        weighted = sum(d["open_amount"] * weights[d["bucket"]] for d in docs)
        estimated = sum(d["open_amount"] * rates[d["bucket"]] for d in docs)
        docs_sorted = sorted(docs, key=lambda d: (-d["days_overdue"], d["doc_entry"]))
        out.append(Candidate(
            rule_id="COB-R1", entity_type="CUSTOMER", entity_id=code, indicator="saldo_vencido_cliente",
            severity=SEVERITY_BY_BUCKET[worst], priority_score=round(weighted * (1 + det), 2),
            observed_value=amount, expected_value=round(threshold, 2),
            impact_potential=amount, impact_estimated=round(estimated, 2),
            impact_method=("potencial = saldo vencido; estimado = Σ saldo × tasa de recuperación del tramo"
                           + (" (tasas supuestas, sin historial)" if params.get("recovery_rates_are_assumptions") else "")),
            resolution_criteria={"type": "overdue_reduction",
                                 "documents": [{"doc_type": d["doc_type"], "doc_entry": d["doc_entry"]} for d in docs_sorted],
                                 "baseline_overdue": amount, "resolved_if_reduction_pct_gte": 80,
                                 "partial_if_reduction_pct_gte": 30},
            payload={"customer_code": code, "customer_name": docs[0].get("customer_name"),
                     "sales_person": docs[0].get("sales_person"), "overdue_amount": amount,
                     "documents": len(docs), "max_days_overdue": docs_sorted[0]["days_overdue"],
                     "worst_bucket": worst, "deterioration_factor": round(det, 3), "threshold": round(threshold, 2)},
            evidence=[{"evidence_id": f"doc:{d['doc_type']}:{d['doc_entry']}", "source": "sm360.open_items",
                       "reference": f"{d['doc_type']} {d['doc_num']}",
                       "values": {k: d[k] for k in ("doc_entry", "doc_num", "due_date", "open_amount",
                                                    "days_overdue", "bucket")}} for d in docs_sorted]))
    return out


def _cob_r2(params: dict, behavior: dict, open_now: dict) -> list[Candidate]:
    p = params["COB-R2"]
    names = {i["customer_code"]: i.get("customer_name") for i in open_now["items"]}
    out = []
    for code, b in sorted(behavior.items()):
        cur, prev = b.get("avg_days_late_current_window"), b.get("avg_days_late_previous_window")
        if cur is None or prev is None or b.get("docs_paid_current_window", 0) < p["min_docs"]:
            continue
        if not (cur > 0 and cur >= p["ratio"] * max(prev, 0) and cur - prev >= p["min_increase_days"]):
            continue
        out.append(Candidate(
            rule_id="COB-R2", entity_type="CUSTOMER", entity_id=code, indicator="deterioro_pago",
            severity="MEDIUM", priority_score=round(b.get("overdue_amount_now", 0) * (1 + _deterioration(b)), 2),
            observed_value=cur, expected_value=prev,
            impact_potential=b.get("overdue_amount_now"), impact_estimated=None,
            impact_method="potencial = saldo vencido actual del cliente",
            resolution_criteria={"type": "payment_delay", "baseline_avg_days_late": cur,
                                 "target_avg_days_late": max(prev, 0), "window_days": p["window_days"]},
            payload={"customer_code": code, "customer_name": names.get(code), **b},
            evidence=[{"evidence_id": f"behavior:{code}", "source": "sm360.payment_behavior",
                       "reference": f"ventana {p['window_days']} días", "values": b}]))
    return out


def _cob_r3(params: dict, open_now: dict, open_before: dict | None) -> list[Candidate]:
    p = params["COB-R3"]
    t = open_now["totals"]
    over60_now = t["by_bucket"].get("61-90", 0) + t["by_bucket"].get(">90", 0)
    over60_before = None
    if open_before is not None:
        b = open_before["totals"]["by_bucket"]
        over60_before = b.get("61-90", 0) + b.get(">90", 0)
    pct_breach = t["overdue_pct"] > p["max_overdue_pct"]
    growth = over60_before is not None and over60_now > over60_before
    if not (pct_breach or growth):
        return []
    return [Candidate(
        rule_id="COB-R3", entity_type="TENANT", entity_id="cartera", indicator="cartera_vencida_empresa",
        severity="HIGH", priority_score=round(t["overdue_amount"], 2),
        observed_value=t["overdue_pct"], expected_value=p["max_overdue_pct"],
        impact_potential=t["overdue_amount"], impact_estimated=None,
        impact_method="potencial = saldo vencido total de la empresa",
        resolution_criteria={"type": "portfolio", "max_overdue_pct": p["max_overdue_pct"],
                             "baseline_over60": over60_now},
        payload={"totals": t, "over60_now": over60_now, "over60_before": over60_before,
                 "pct_breach": pct_breach, "over60_growth": growth, "compare_days": p["compare_days"]},
        evidence=[{"evidence_id": "totals", "source": "sm360.open_items", "reference": "totales de cartera",
                   "values": {"now": t, "over60_before": over60_before}}])]


# ------------------------------------------------------------------ acciones
ACTIONS = {
    # plantilla: (tipo, efecto externo = contacto con terceros => aprobación humana obligatoria)
    "LLAMADA_SEGUIMIENTO": ("TASK", True),
    "CORREO_RECORDATORIO_INTERNO": ("TASK", False),
    "REVISAR_CONDICIONES_CREDITO": ("TASK", False),
    "ESCALAR_A_GERENCIA": ("ISSUE", False),
    "PROPONER_CONVENIO": ("TASK", True),
}


def action_for(c: Candidate) -> dict | None:
    """Plantilla determinística (fallback permanente; la IA de la Fase 3 solo puede elegir del catálogo)."""
    if c.rule_id == "COB-R1":
        template = {"LOW": "CORREO_RECORDATORIO_INTERNO", "MEDIUM": "LLAMADA_SEGUIMIENTO",
                    "HIGH": "LLAMADA_SEGUIMIENTO", "CRITICAL": "ESCALAR_A_GERENCIA"}[c.severity]
        name = c.payload.get("customer_name") or c.entity_id
        title = f"Cobranza {name}: {clp(c.payload['overdue_amount'])} vencidos"
        description = (f"El cliente {name} ({c.entity_id}) tiene {clp(c.payload['overdue_amount'])} vencidos en "
                       f"{c.payload['documents']} documento(s); el más antiguo con {c.payload['max_days_overdue']} "
                       f"días de atraso (tramo {c.payload['worst_bucket']}).")
    elif c.rule_id == "COB-R2":
        template = "REVISAR_CONDICIONES_CREDITO"
        name = c.payload.get("customer_name") or c.entity_id
        title = f"Deterioro de pago: {name}"
        description = (f"El atraso promedio de {name} ({c.entity_id}) pasó de "
                       f"{c.expected_value:g} a {c.observed_value:g} días entre las dos últimas ventanas.")
    elif c.rule_id == "COB-R3":
        template = "ESCALAR_A_GERENCIA"
        title = f"Cartera vencida de la empresa: {c.observed_value:g} %"
        description = (f"La cartera vencida es {clp(c.payload['totals']['overdue_amount'])} "
                       f"({c.observed_value:g} % del total; umbral {c.expected_value:g} %).")
    else:
        return None  # COB-D: hallazgo técnico, sin acción de negocio
    kind, external = ACTIONS[template]
    return {"action_template": template, "kind": kind, "external_effect": external,
            "title": title, "description": description}
